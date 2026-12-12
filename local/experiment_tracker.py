"""One append-only experiment ledger for workbench jobs and research stages."""
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from importlib.metadata import PackageNotFoundError, version
import json
from pathlib import Path
import sqlite3
import uuid

from storage import json_value

ROOT = Path(__file__).resolve().parent
DEFAULT_LEDGER = ROOT / "data" / "experiments.sqlite3"
SECRET_FIELDS = {"api_key", "api_secret", "access_token", "refresh_token", "password",
                 "authorization", "openai_api_key", "secret_key", "api_secret_key"}


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def digest(path):
    with Path(path).open("rb") as stream:
        return sha256_stream(stream)


def sha256_stream(stream):
    checksum = sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        checksum.update(chunk)
    return checksum.hexdigest()


def identity(value):
    return sha256(json.dumps(json_value(value), ensure_ascii=False, sort_keys=True,
                             separators=(",", ":")).encode()).hexdigest()


def _safe(value):
    if isinstance(value, dict):
        output = {}
        for key, item in value.items():
            if key.casefold() in SECRET_FIELDS:
                continue
            output[key] = {"sha256": identity(item)} if key in {"code", "strategy_code"} else _safe(item)
        return output
    if isinstance(value, (list, tuple)):
        return [_safe(item) for item in value]
    return value


def package_version(name):
    try:
        return version(name)
    except PackageNotFoundError:
        return None


class ExperimentTracker:
    def __init__(self, path=DEFAULT_LEDGER):
        self.path = Path(path)
        self.path.parent.mkdir(exist_ok=True, parents=True)
        with self.connect() as connection:
            connection.execute("""CREATE TABLE IF NOT EXISTS experiment_events (
                sequence INTEGER PRIMARY KEY, run_id TEXT NOT NULL, at_utc TEXT NOT NULL,
                kind TEXT NOT NULL, stage TEXT NOT NULL, detail_json TEXT NOT NULL)""")
            connection.execute("""CREATE INDEX IF NOT EXISTS experiment_by_run
                ON experiment_events(run_id,sequence)""")
            connection.execute("""CREATE UNIQUE INDEX IF NOT EXISTS experiment_one_job_terminal
                ON experiment_events(run_id) WHERE stage='job_terminal'""")

    @contextmanager
    def connect(self):
        connection = sqlite3.connect(self.path, timeout=30)
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def record(self, run_id, kind, stage, **detail):
        with self.connect() as connection:
            connection.execute("""INSERT INTO experiment_events
                (run_id,at_utc,kind,stage,detail_json) VALUES (?,?,?,?,?)""",
                (run_id, utc_now(), kind, stage,
                 json.dumps(json_value(_safe(detail)), ensure_ascii=False, allow_nan=False)))

    def terminal(self, run_id, kind, status, *, exit_code=None, error=None):
        with self.connect() as connection:
            connection.execute("""INSERT OR IGNORE INTO experiment_events
                (run_id,at_utc,kind,stage,detail_json) VALUES (?,?,?,?,?)""",
                (run_id, utc_now(), kind, 'job_terminal', json.dumps(
                    {'status':status,'exit_code':exit_code,'error':error}, ensure_ascii=False)))

    def artifact(self, run_id, kind, role, path):
        path = Path(path)
        self.record(run_id, kind, "artifact", role=role, path=str(path), bytes=path.stat().st_size,
                    sha256=digest(path))

    @contextmanager
    def attempt(self, kind, request, *, run_id=None, parent=None, candidate_ids=None):
        run_id = run_id or uuid.uuid4().hex
        safe = _safe(request)
        self.record(run_id, kind, "started", parent=parent, request=safe, request_sha256=identity(safe),
                    candidates=candidate_ids, candidate_universe="declared" if candidate_ids is not None else "unknown",
                    runtime={name: package_version(name) for name in ("pyqlib", "numpy", "pandas")})
        try:
            yield run_id
        except BaseException as error:
            self.record(run_id, kind, "failed", type=type(error).__name__, message=str(error)[:1000])
            raise
        else:
            self.record(run_id, kind, "completed")

    def events(self, run_id):
        with self.connect() as connection:
            rows = connection.execute("""SELECT at_utc,kind,stage,detail_json FROM experiment_events
                WHERE run_id=? ORDER BY sequence""", (run_id,)).fetchall()
        return [dict(at_utc=at, kind=kind, stage=stage, detail=json.loads(detail))
                for at, kind, stage, detail in rows]
