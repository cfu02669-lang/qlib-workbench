"""Public headless API for the same tasks used by the Qlib workbench."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
from tempfile import TemporaryDirectory
import time
import uuid

import psutil
import yaml

from experiment_tracker import ExperimentTracker, digest
from job_config import ROOT, build
from job_manager import MAX_QUERY_SLOTS, cancel_job, job_state, recover_jobs, submission_lock, update_job
from storage import atomic_json, atomic_text, read_object

RESEARCH_KINDS = ("check", "query", "backtest", "stress", "rolling", "independent",
                  "binance_backtest", "strategy_validation", "maintenance", "research_review")
GUI_KINDS = (*RESEARCH_KINDS, "import", "binance_online")
COMMON_ARTIFACTS = ("research_result.json", "research_report.md", "artifact_manifest.json", "result.json", "query.csv", "net_returns.csv", "trades.csv", "wfo_curves.npz",
                    "trades.csv.opt_surface.csv", "trades.csv.opt_surface.parquet",
                    "baseline_reconciliation.json", "bar_permutation/manifest.json", "factor_rank_ic.csv",
                    "walk_forward_ic.csv", "risk_weights.csv")


def canonical_sha(value):
    data = json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(data).hexdigest()


def capabilities():
    return {"schema_version": 1, "kinds": list(RESEARCH_KINDS), "checkouts_required": True,
            "dispatch": {"read_only_query_slots": MAX_QUERY_SLOTS, "shared_query_and_research_slots": MAX_QUERY_SLOTS, "exclusive_slots": 1,
                         "exclusive_jobs_wait_for_queries": True},
            "controls": ["describe", "preflight", "status", "receipt", "cancel", "idempotency_key",
                         "batch", "resume", "health"]}


def describe(kind):
    if kind not in RESEARCH_KINDS:
        raise ValueError('Unknown task kind')
    schema = {"schema_version":1,"kind":kind,"headless":True}
    if kind=='strategy_validation':
        schema.update(modes=['ohlc','portfolio','native_cost','rd_shadow','rd_study'],
                      rd_study={'protocol':'sector_matched_five_session',
                                'inputs':['candidates','protocol','start','end','data_panel','forward'],
                                'scope':'native development research with explicit admission gates'},
                      rd_shadow={'inputs':['returns_panel','returns_sha256','baseline','development_end','historical_start'],
                                 'scope':'sealed historical RD ledger', 'admission_state':'blocked'})
    if kind=='research_review':
        from research_review import RESERVED
        schema.update(inputs={
            'database_id':'logical Qlib database for source admission',
            'account_run':'local:dual_ma_… or mlflow:… from a completed native account',
            'validation_job':'existing strategy_validation job id',
            'panel':{'format':['csv','parquet'],'required_columns':sorted(RESERVED),
                     'with':['features','development_end'],'timestamp_unit':'ISO 8601 with timezone'},
            'risk':'returns and metadata files with past-only estimation and industry/Beta constraints',
            'forward':'previously frozen observation ID, outcomes file and source snapshot'},
            stages=['data_quality','governance','financial_verification','risk','robustness','forward'],
            result_admission=['reviewed','partial','blocked'],
            runner={'require_admission':'reviewed',
                    'meaning':'Optional batch task gate. Preserves the receipt and blocks dependents if admission is not reviewed.'})
    return schema


def prepare(kind, params):
    if kind not in GUI_KINDS or not isinstance(params, dict):
        raise ValueError("Unknown task kind or invalid parameters object")
    payload = dict(params)
    database_id = payload.get("database_id")
    if database_id and kind in {"query", "check", "backtest", "stress", "rolling", "independent"}:
        from subdatabases import database
        key = "provider_uri" if kind in {"check", "backtest", "stress", "rolling"} else "provider"
        payload.setdefault(key, database(database_id)["provider"])
    if kind == "binance_online":
        from binance_online import normalize, ready
        payload = normalize(payload)
        if not ready():
            raise ValueError('请先在币安连接保存并确认Demo Trading模拟盘专用密钥；旧密钥不会用于在线交易')
        if not payload.get('resume_id') and not payload.get('strategy_code'):
            raise ValueError('请在自由代码编辑器中填写策略代码')
    if kind == "binance_backtest":
        from binance_history import normalize
        if not payload.get("strategy_code"):
            raise ValueError('请在自由代码编辑器中填写策略代码')
        payload = normalize(payload)
    elif kind == "strategy_validation":
        from strategy_validation import normalize
        payload = normalize(payload)
    elif kind == "independent":
        from web.independent import normalize
        payload = normalize(payload)
    elif kind == 'research_review':
        from research_review import normalize, seal_inputs
        payload = normalize(payload)
        payload['input_sha256'] = seal_inputs(payload)
    elif kind == "maintenance":
        stale_days = payload.get("stale_days", 30)
        if type(stale_days) is not int or not 1 <= stale_days <= 3650:
            raise ValueError("stale_days must be an integer from 1 to 3650")
        payload = {"stale_days": stale_days}

    prepared = build(payload) if kind in {"check", "backtest", "stress", "rolling"} else None
    if kind in {"stress", "rolling"} and prepared.get("ml_evaluation", {}).get("stage") == "final_holdout":
        raise ValueError("最终留出验收只运行一次；滚动和成本调试请使用开发阶段")
    return payload, prepared


class Workbench:
    def __init__(self, jobs=None):
        self.jobs = Path(jobs or ROOT / "jobs").resolve()
        self.jobs.mkdir(exist_ok=True, parents=True)

    def preflight(self, kind, params):
        if kind not in RESEARCH_KINDS:
            raise ValueError('Unknown or unavailable task kind')
        normalized, workflow = prepare(kind,params)
        # Do not return strategy bodies or trading credentials in the receipt.
        return {"schema_version":1,"kind":kind,"admission":"configuration_valid",
                "request_sha256":canonical_sha({"kind":kind,"params":params}),
                "normalized_fields":sorted(normalized),"workflow_prepared":workflow is not None,
                'input_sha256':normalized.get('input_sha256',{})}

    def _path(self, identifier):
        if not isinstance(identifier, str) or not re.fullmatch(r"[0-9a-f]{12}", identifier):
            raise ValueError("Invalid job id")
        directory = self.jobs / identifier
        if directory.is_symlink() or not (directory / "job.json").is_file():
            raise ValueError("Unknown job")
        return directory

    def submit(self, kind, params, *, key=None, cpu_threads=None, device='cpu', _gui=False):
        if kind not in (GUI_KINDS if _gui else RESEARCH_KINDS):
            raise ValueError("Unknown or unavailable task kind")
        if key is not None and (not isinstance(key, str) or not 1 <= len(key) <= 200):
            raise ValueError("Invalid idempotency key")
        if cpu_threads is not None and (type(cpu_threads) is not int or not 1 <= cpu_threads <= 16):
            raise ValueError("cpu_threads must be an integer from 1 to 16")
        if device not in ('cpu','cuda'):
            raise ValueError('Device must be cpu or cuda')
        if device=='cuda':
            from runtime_identity import compute_inventory
            from ml_registry import MODELS
            if (kind!='backtest' or not isinstance(params,dict) or
                    MODELS.get(params.get('model_id'),{}).get('dependency')!='torch'):
                raise ValueError('CUDA is available only for an explicitly selected PyTorch ML backtest')
            if not compute_inventory()['cuda']['available']:
                raise ValueError('CUDA request cannot run with the installed PyTorch build')
        prepared_request = prepare(kind,params) if kind in {'binance_online','binance_backtest','research_review','strategy_validation'} else None
        identity={'kind':kind,'params':params,'cpu_threads':cpu_threads}
        if kind=='research_review':identity['input_sha256']=prepared_request[0]['input_sha256']
        if device!='cpu':identity['device']=device
        fingerprint=canonical_sha(identity)
        identifier = canonical_sha(key)[:12] if key is not None else uuid.uuid4().hex[:12]
        directory = self.jobs / identifier

        def existing():
            receipt = self.status(identifier)
            if receipt.get("request_sha256") != fingerprint:
                raise ValueError("Idempotency key already belongs to a different request")
            return receipt

        if directory.exists():
            return existing()
        shared = kind == "query" or (kind == "strategy_validation" and prepared_request[0].get("mode") == "rd_study")
        with submission_lock(self.jobs, query=shared) as slot:
            if directory.exists():
                return existing()
            payload, workflow = prepared_request or prepare(kind, params)
            if workflow is not None:
                workflow['ml_compute_device']=device
            if cpu_threads is not None and workflow:
                from job_config import apply_thread_budget
                apply_thread_budget(workflow, cpu_threads)
            with TemporaryDirectory(prefix=".prepare-", dir=self.jobs) as staging:
                staged = Path(staging)
                if kind == "independent":
                    atomic_text(staged / "strategy.py", payload["code"])
                if workflow is not None:
                    atomic_text(staged / "workflow.yaml", yaml.safe_dump(workflow, allow_unicode=True, sort_keys=False))
                atomic_json(staged / "request.json", payload)
                atomic_json(staged / "job.json", {
                    "id": identifier, "kind": kind, "database_id": payload.get("database_id"),
                    "model_id": workflow.get("ml_model_id") if workflow else None,
                    "status": "running", "spawn_pending": True, "tracker_enabled": True,
                    "created": datetime.now(timezone.utc).isoformat(), "read_slot": slot,
                    "resource_class": "research" if shared and kind!="query" else None,
                    "cpu_threads": cpu_threads, "device":device, "request_sha256": fingerprint,
                })
                staged.rename(directory)
            output = (directory / "log.txt").open("wb")
            env = {**os.environ, "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1",
                   "MLFLOW_ALLOW_FILE_STORE": "true", "MLFLOW_DISABLE_AGENT_HINT": "1"}
            limit = cpu_threads or (1 if shared else None)
            env['QLIB_WORKBENCH_DEVICE']=device
            if limit:
                env['QLIB_WORKBENCH_THREADS']=str(limit)
                for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
                             "NUMEXPR_NUM_THREADS", "NUMBA_NUM_THREADS"):
                    env[name] = str(limit)
            try:
                worker = subprocess.Popen([sys.executable, str(ROOT / "web" / "worker.py"), kind, str(directory)],
                                          cwd=ROOT, env=env, stdout=output, stderr=subprocess.STDOUT,
                                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                                          start_new_session=os.name != "nt")
            except OSError as error:
                output.close()
                update_job(directory, status="failed", spawn_pending=False, exit_code=1, error=str(error))
                raise
            try:
                update_job(directory, _if_spawn_pending=True, pid=worker.pid,
                           process_created=psutil.Process(worker.pid).create_time())
            except psutil.NoSuchProcess:
                pass

            def reap():
                exit_code = worker.wait()
                output.close()
                status = read_object(directory / "job.json").get("status")
                if status in {"running", "starting"}:
                    update_job(directory, status="failed" if exit_code else "success",
                               exit_code=exit_code, spawn_pending=False)

            threading.Thread(target=reap, daemon=True).start()
            return read_object(directory / "job.json")

    def status(self, identifier):
        return job_state(self._path(identifier))

    def wait(self, identifier, *, timeout=None):
        if timeout is not None and timeout < 0:
            raise ValueError("timeout must be nonnegative")
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            state = self.status(identifier)
            if state["status"] not in {"running", "starting"}:
                return self.receipt(identifier)
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError(f"Job {identifier} is still running")
            time.sleep(0.25)

    def receipt(self, identifier, *, events=False):
        directory = self._path(identifier)
        status = self.status(identifier)
        terminal = status["status"] not in {"running", "starting"}
        result, result_error = None, None
        if (directory / 'result.json').is_file():
            try:
                result = read_object(directory / 'result.json')
            except (OSError, ValueError, TypeError) as error:
                result_error = str(error)
        artifacts = []
        if terminal:
            files = (*COMMON_ARTIFACTS, *(f"fee_x{k}/{name}" for k in (1,2,3)
                                          for name in ("report.csv", "summary.json")))
            for filename in files:
                artifact = directory / filename
                if artifact.is_file() and artifact.resolve().is_relative_to(directory):
                    artifacts.append({"path": filename, "sha256": digest(artifact), "bytes": artifact.stat().st_size})
        report = {"schema_version": 1, "job": status, "directory": str(directory),
                  "result": result, "artifacts": artifacts}
        if result_error:
            report['result_error'] = result_error
        if events:
            report["events"] = ExperimentTracker().events(identifier)
        return report

    def cancel(self, identifier):
        return cancel_job(self._path(identifier))

    def health(self):
        from runtime_identity import runtime_identity, compute_inventory
        states = recover_jobs(self.jobs)
        active = [{"id": state["id"], "kind": state["kind"], "read_slot": state.get("read_slot")}
                  for state in states if state["status"] in {"running", "starting"}]
        return {"schema_version":1, "runtime":runtime_identity(), "active":active,
                "cpu_count":os.cpu_count(), "available_ram":psutil.virtual_memory().available,
                "query_slots":MAX_QUERY_SLOTS,"compute":compute_inventory()}
