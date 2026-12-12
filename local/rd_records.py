"""Durable RD evidence, verified checkpoints and exact historical result reuse."""
from pathlib import Path
import json
import re

import pandas as pd
from filelock import FileLock

from experiment_tracker import ExperimentTracker, digest, identity, utc_now, package_version
from storage import atomic_json, atomic_text, read_object

ROOT = Path(__file__).resolve().parent
ACCOUNT_FILES = ("report.csv", "positions.pkl", "orders_and_fills.json", "requested_orders.json",
                 "statements.json", "targets.csv", "summary.json")


def implementation_seal():
    names = ("rd_experiment.py", "rd_study.py", "rd_native_account.py", "rd_records.py",
             "research_methods.py", "research_protocol.py", "strategy_validation.py", "settlement.py")
    sealed = {name: digest(ROOT / name) for name in names}
    for name in ("backtest/account.py", "backtest/executor.py", "backtest/exchange.py",
                 "backtest/position.py", "contrib/strategy/signal_strategy.py"):
        sealed["qlib/" + name] = digest(ROOT.parent/"qlib"/name)
    for path in sorted((ROOT/"vendor/daru/backtester").glob("*.py")):
        sealed["daru/" + path.name] = digest(path)
    for package in ("pyqlib","numpy","pandas","scipy","cvxpy"):
        sealed["runtime/" + package] = package_version(package)
    return sealed


def request_key(request, source):
    values = {key: value for key, value in request.items() if key not in ("resume_from", "reuse_results")}
    return identity({"request": values, "source": source, "implementation": implementation_seal()})


def checked_files(directory, manifest):
    directory = Path(directory).resolve()
    for name, checksum in manifest.items():
        path = (directory / name).resolve()
        if not path.is_relative_to(directory) or not path.is_file() or digest(path) != checksum:
            raise ValueError("Checkpoint artifact is missing or changed: " + name)
        if path.name == "account_checkpoint.json":
            checkpoint = read_object(path)
            checked_files(checkpoint["directory"], checkpoint["artifacts"])


def completed_account(folder, key):
    checkpoint = Path(folder) / "account_checkpoint.json"
    if not checkpoint.is_file():
        return None
    value = read_object(checkpoint)
    if value["key"] != key:
        raise ValueError("Account checkpoint belongs to different inputs")
    directory = Path(value["directory"]).resolve()
    checked_files(directory, value["artifacts"])
    report = pd.read_csv(directory / "report.csv", index_col=0, parse_dates=True)
    summary = read_object(directory / "summary.json")
    summary.update(artifact_directory=str(directory), checkpoint_reused=True)
    return (report["return"] - report["cost"]).rename(value.get("series_name")), summary


def run_checkpointed_account(targets, provider, settings, output, scenario, execute, resume=None):
    key = identity({"targets": targets.to_csv(float_format="%.17g"), "provider": str(provider),
                    "settings": settings, "scenario": scenario, "implementation": implementation_seal()})
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    with FileLock(str(output / ".account.lock"), timeout=0):
        for source in (output, Path(resume) if resume else output):
            reused = completed_account(source, key)
            if reused is not None:
                if source != output:
                    atomic_json(output / "account_checkpoint.json", read_object(source/"account_checkpoint.json"))
                return reused
        attempt = 1
        while (output / ("attempt_" + str(attempt))).exists():
            attempt += 1
        actual = output / ("attempt_" + str(attempt))
        values, summary = execute(targets, provider, settings, actual, **scenario)
        manifest = {name: digest(actual / name) for name in ACCOUNT_FILES}
        atomic_json(output / "account_checkpoint.json",
                    {"key": key, "directory": str(actual.resolve()), "artifacts": manifest, "series_name": values.name})
        summary.update(artifact_directory=str(actual.resolve()), checkpoint_reused=False)
        return values, summary


class StudyHistory:
    def __init__(self, tracker=None):
        self.tracker = tracker or ExperimentTracker()
        with self.tracker.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS rd_study_history(
                job_id TEXT PRIMARY KEY, study_key TEXT NOT NULL, registered_at TEXT NOT NULL,
                phase TEXT NOT NULL, execution_status TEXT NOT NULL, admission_state TEXT NOT NULL,
                result_path TEXT NOT NULL, result_sha256 TEXT NOT NULL, request_json TEXT NOT NULL)""")
            db.execute("CREATE INDEX IF NOT EXISTS rd_study_key ON rd_study_history(study_key)")

    def lookup(self, key):
        with self.tracker.connect() as db:
            rows = db.execute("""SELECT job_id,result_path,result_sha256 FROM rd_study_history
                WHERE study_key=? AND execution_status='completed' ORDER BY registered_at DESC""", (key,)).fetchall()
        for job, raw, checksum in rows:
            path = Path(raw)
            if path.is_file() and digest(path) == checksum:
                result = read_object(path)
                manifest = result.get("artifact_manifest", {})
                checked_files(path.parent, manifest)
                reference = result.get("reference_artifacts")
                if reference:
                    checked_files(reference["directory"], reference["manifest"])
                return job, result
        return None

    def record(self, key, request, output, result):
        path = Path(output) / "research_result.json"
        with self.tracker.connect() as db:
            db.execute("INSERT OR REPLACE INTO rd_study_history VALUES(?,?,?,?,?,?,?,?,?)",
                       (Path(output).name, key, utc_now(), request["phase"], result["execution_status"],
                        result["admission_state"], str(path.resolve()), digest(path),
                        json.dumps(request, sort_keys=True)))

    def recent(self, limit=20):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("History limit must be between 1 and 100")
        with self.tracker.connect() as db:
            rows = db.execute("""SELECT job_id,registered_at,phase,execution_status,admission_state,
                              result_path,request_json FROM rd_study_history
                              ORDER BY registered_at DESC LIMIT ?""", (limit,)).fetchall()
        return [{"job_id": job, "registered_at": at, "phase": phase, "execution_status": execution,
                 "admission_state": admission, "result_path": path,
                 "candidates": json.loads(raw)["candidates"]}
                for job, at, phase, execution, admission, path, raw in rows]


def finalize_study(request, output, result, key):
    output = Path(output)
    failed = [name for name, stage in result.get("stages", {}).items() if stage.get("status") == "failed"]
    failed += [name for name, item in result.get("candidates", {}).items() if item.get("status") == "failed"]
    result.update(schema_version=2, study_key=key, phase=request["phase"], execution_status="failed" if failed else "completed",
                  scientific_state="evidence_blocked" if result.get("admission_state") == "blocked" else "reviewed",
                  independent=False, failed_steps=failed)
    manifest = {}
    for path in output.rglob("*"):
        if (path.is_file() and not path.is_symlink() and path.name not in {
                "result.json", "progress.json", "job.json", "log.txt", "research_result.json",
                "artifact_manifest.json", "research_report.md"} and not path.name.startswith(".")):
            manifest[path.relative_to(output).as_posix()] = digest(path)
    result["artifact_manifest"] = manifest
    atomic_json(output / "artifact_manifest.json", manifest)
    lines = ["# RD research result", "", "Phase " + request["phase"],
             "", "Execution " + result["execution_status"],
             "", "Research admission " + result["admission_state"],
             "", "Evidence scope is exposed historical data. Independent observations added: 0.", "",
             "| Stage | State |", "| --- | --- |"]
    lines += ["| " + name + " | " + str(value.get("status")) + " |"
              for name, value in result.get("stages", {}).items()]
    lines += ["", "| Candidate | Conclusion | Mean daily increment (bp) |",
              "| --- | --- | --- |"]
    lines += ["| " + name + " | " + str(value.get("hypothesis_test",value.get("status"))) +
              " | " + str(value.get("mean_daily_increment_bps")) + " |"
              for name, value in result.get("candidates", {}).items()]
    if result.get("reused_from"):
        lines += ["", "Reused result from " + result["reused_from"] + ". This adds no independent sample."]
    atomic_text(output / "research_report.md", "\n".join(lines) + "\n")
    atomic_json(output / "research_result.json", result)
    atomic_json(output / "progress.json", result)
    if not result.get("reused_from"):
        StudyHistory().record(key, request, output, result)
    return result

