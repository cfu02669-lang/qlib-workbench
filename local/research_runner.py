"""Persistent, resumable local planner for registered offline workbench jobs."""
from datetime import datetime, timezone
from pathlib import Path
import re
import time
import uuid

from filelock import FileLock
import psutil

from job_manager import ACTIVE, JobBusy, MAX_QUERY_SLOTS
from storage import atomic_json, read_object
from workbench_api import RESEARCH_KINDS, Workbench, canonical_sha

TASK_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
TERMINAL = {"success", "failed", "blocked", "cancelled"}
DATASET_KEYS = {"provider", "provider_uri"}


def _clock(value):
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("not_before must include a timezone")
    return stamp.timestamp()


def _integer(value, name, lower, upper):
    if type(value) is not int or not lower <= value <= upper:
        raise ValueError(f"{name} must be an integer from {lower} to {upper}")
    return value


def _refs(value):
    if isinstance(value, dict):
        if set(value) == {"$result"}:
            reference = value["$result"]
            if not isinstance(reference, str) or not re.fullmatch(r"[A-Za-z0-9_-]+:[A-Za-z0-9_.-]+", reference):
                raise ValueError("Invalid result reference")
            yield reference.split(":", 1)[0]
        else:
            for child in value.values():
                yield from _refs(child)
    elif isinstance(value, list):
        for child in value:
            yield from _refs(child)


def normalize(plan):
    if not isinstance(plan, dict) or plan.get("schema_version") != 1:
        raise ValueError("Expected a batch with schema_version 1")
    if set(plan) - {"schema_version", "tasks", "resources", "requires", "not_before"}:
        raise ValueError("Unknown batch fields")
    tasks = plan.get("tasks")
    if not isinstance(tasks, list) or not 1 <= len(tasks) <= 100:
        raise ValueError("A batch must contain 1–100 tasks")
    resources = plan.get("resources", {})
    requires = plan.get("requires", {})
    if (not isinstance(resources, dict) or not isinstance(requires, dict)
            or set(resources) - {"max_inflight", "cpu_threads", "min_available_ram_mb"}
            or set(requires) - {"pyqlib", "git_revision", "source_sha256", "databases", "research_inputs"}):
        raise ValueError("Invalid resources or destination requirements")
    normalized = {"schema_version":1, "tasks":[],
                  "resources":{"max_inflight":_integer(resources.get("max_inflight",1),"max_inflight",1,MAX_QUERY_SLOTS),
                               "cpu_threads":_integer(resources.get("cpu_threads",1),"cpu_threads",1,16),
                               "min_available_ram_mb":_integer(resources.get("min_available_ram_mb",0),"min_available_ram_mb",0,2**20)},
                  "requires":requires}
    if plan.get("not_before"):
        _clock(plan["not_before"])
        normalized["not_before"] = plan["not_before"]
    ids = set()
    for task in tasks:
        if (not isinstance(task, dict) or set(task) - {"id","kind","params","after","retries","timeout_seconds","device","require_admission"}
                or not isinstance(task.get("id"), str) or not TASK_ID.fullmatch(task["id"])
                or task["id"] in ids or task.get("kind") not in RESEARCH_KINDS
                or not isinstance(task.get("params",{}),dict)):
            raise ValueError("Invalid, duplicate or unavailable batch task")
        after = task.get("after", [])
        if not isinstance(after,list) or any(not isinstance(dep,str) for dep in after) or len(set(after)) != len(after):
            raise ValueError("after must be a list of distinct task ids")
        params = task.get("params", {})
        retries = _integer(task.get('retries',0),'retries',0,2)
        evaluation = params.get('ml_evaluation')
        if retries and isinstance(evaluation,dict) and evaluation.get('stage') == 'final_holdout':
            raise ValueError('Final holdout tasks cannot be retried automatically')
        if not set(_refs(params)) <= set(after):
            raise ValueError("Result references must be listed in after")
        admission = task.get('require_admission')
        if 'require_admission' in task and ((task['kind'] != 'research_review'
                and not (task['kind']=='strategy_validation' and params.get('mode')=='rd_study')) or admission != 'reviewed'):
            raise ValueError('require_admission must be reviewed and needs research_review or rd_study')
        device=task.get('device','cpu')
        if device not in ('cpu','cuda'):raise ValueError('Invalid task device')
        normalized["tasks"].append({"id":task["id"],"kind":task["kind"],"params":params,"after":after,
                                    **({'device':device} if device!='cpu' else {}),
                                    **({"require_admission":admission} if admission else {}),
                                    "retries":retries,
                                    "timeout_seconds":_integer(task.get("timeout_seconds",0),"timeout_seconds",0,7*86400)})
        ids.add(task["id"])
    pending = {task["id"]: set(task["after"]) for task in normalized["tasks"]}
    while pending:
        ready = {identifier for identifier, deps in pending.items() if not deps}
        if not ready:
            raise ValueError("Unknown dependency or dependency cycle")
        pending = {identifier:deps-ready for identifier,deps in pending.items() if identifier not in ready}
    canonical_sha(normalized)
    return normalized


def _bind(value, state):
    if isinstance(value, dict):
        if set(value) == {"$result"}:
            identifier, path = value["$result"].split(":",1)
            result = state[identifier]["receipt"]["result"]
            for key in path.split("."):
                if not isinstance(result,dict) or key not in result:
                    raise ValueError(f"Missing dependency result {value['$result']}")
                result = result[key]
            return result
        return {key:_bind(child,state) for key,child in value.items()}
    if isinstance(value,list):
        return [_bind(child,state) for child in value]
    return value


def portable_plan(plan):
    """Bind a transferable plan to this source build and logical data catalogs."""
    from runtime_identity import runtime_identity, source_fingerprint
    from subdatabases import database
    plan = normalize(plan)
    runtime = runtime_identity()
    bound = plan["requires"]
    bound.setdefault("pyqlib",runtime["pyqlib"])
    bound.setdefault("source_sha256",source_fingerprint())
    if runtime["git_revision"]:
        bound.setdefault("git_revision",runtime["git_revision"])
    catalogs = bound.setdefault("databases",{})
    if not isinstance(catalogs,dict):
        raise ValueError("requires.databases must be an object")
    for task in plan["tasks"]:
        params = task["params"]
        if any(name in params for name in DATASET_KEYS):
            raise ValueError("Portable plans use database_id instead of a provider path")
        if task["kind"] in {"query","check","backtest","rolling","stress","independent"} and not params.get("database_id"):
            raise ValueError(f"{task['id']} requires an explicit database_id")
        if task["kind"] == "strategy_validation" and params.get("mode","ohlc") == "ohlc" and not params.get("database_id"):
            raise ValueError(f"{task['id']} requires an explicit database_id")
        if task['kind']=='research_review':
            if set(params)&{'forward','account_run','validation_job'}:
                raise ValueError('Existing account, forward and validation IDs must be matched locally on the destination')
            if set(params)&{'panel','risk'}:
                from research_review import normalize as normalize_review, seal_inputs
                normalized=normalize_review(params)
                sealed=seal_inputs(normalized)
                if 'panel' in params:params['panel']=normalized['panel']
                if 'risk' in params:
                    for name in ('returns','metadata'):
                        params['risk'][name]=normalized['risk'][name]
                expected=bound.setdefault('research_inputs',{})
                if not isinstance(expected,dict):
                    raise ValueError('requires.research_inputs must map local evidence paths to SHA-256')
                for name, checksum in sealed.items():
                    if expected.setdefault(name,checksum)!=checksum:
                        raise ValueError(f'Conflicting evidence seal: {name}')
        if task["kind"] == "strategy_validation" and params.get("mode") in ("rd_shadow", "rd_study"):
            raise ValueError("RD shadow validation uses a sealed local returns ledger")
        if task["kind"] == "binance_backtest":
            raise ValueError("Binance replay depends on a destination snapshot; submit it locally")
        logical = params.get("database_id")
        if logical:
            fingerprint = database(logical).get("catalog_id")
            if not fingerprint:
                raise ValueError(f"Missing catalog identity for {logical}")
            if catalogs.setdefault(logical,fingerprint)!=fingerprint:
                raise ValueError(f"Incompatible catalog identity for {logical}")
        for name in ("run_id","run_ids"):
            value = params.get(name)
            values = value if isinstance(value,list) else [value]
            if any(isinstance(item,str) and item.startswith(("local:","mlflow:")) for item in values):
                raise ValueError("Portable validation uses results from declared predecessors")
    _destination_check(plan)
    return plan


def _destination_check(plan):
    from runtime_identity import runtime_identity, source_fingerprint
    from subdatabases import database
    runtime = runtime_identity()
    if not runtime["checkout_runtime"]:
        raise ValueError("Destination needs the built Qlib checkout")
    requires = plan["requires"]
    for key in ("pyqlib","git_revision"):
        if key in requires and runtime[key] != requires[key]:
            raise ValueError(f"Destination {key} does not match batch")
    if 'source_sha256' in requires and source_fingerprint()!=requires['source_sha256']:
        raise ValueError('Destination checkout source differs from the exported batch')
    inputs=requires.get('research_inputs',{})
    if not isinstance(inputs,dict):raise ValueError('requires.research_inputs must be a hash map')
    if inputs:
        from research_review import source_path
        from experiment_tracker import digest
        for name,checksum in inputs.items():
            if digest(source_path(name))!=checksum:raise ValueError(f'Destination evidence differs: {name}')
    expected = requires.get("databases", {})
    if not isinstance(expected,dict):
        raise ValueError("requires.databases must map logical IDs to catalog IDs")
    for logical, fingerprint in expected.items():
        if not isinstance(fingerprint,str) or not fingerprint or database(logical).get("catalog_id") != fingerprint:
            raise ValueError(f"Destination database catalog mismatch: {logical}")


def run_batch(plan, directory, *, once=False, api=None):
    plan = normalize(plan)
    directory = Path(directory).resolve()
    directory.mkdir(parents=True,exist_ok=True)
    with FileLock(str(directory / ".runner.lock"),timeout=0):
        return _run_batch(plan, directory, once, api)


def _run_batch(plan, directory, once, api):
    api = api or Workbench()
    digest = canonical_sha(plan)
    state_file = directory / "state.json"
    if state_file.exists():
        state = read_object(state_file)
        if state["plan_sha256"] != digest:
            raise ValueError("Resume requires the identical plan and batch directory")
    else:
        saved_plan = directory/'plan.json'
        if saved_plan.exists() and canonical_sha(read_object(saved_plan)) != digest:
            raise ValueError('Batch directory already contains a different plan')
        atomic_json(saved_plan,plan)
        state = {"schema_version":1,"batch_id":uuid.uuid4().hex,"plan_sha256":digest,
                 "status":"pending","tasks":{task["id"]:{"status":"pending","attempts":[]} for task in plan["tasks"]}}
        atomic_json(state_file,state)
    _destination_check(plan)
    while True:
        changed = _step(plan, state, state_file, api)
        statuses = [entry["status"] for entry in state["tasks"].values()]
        state["status"] = ("success" if all(item=="success" for item in statuses) else "failed") if all(
            item in TERMINAL for item in statuses) else ("running" if "running" in statuses else "pending")
        atomic_json(state_file,state)
        if once or state["status"] in TERMINAL:
            return state
        if not changed:
            time.sleep(0.5)


def _step(plan, state, path, api):
    changed = False
    entries = state["tasks"]
    for task in plan["tasks"]:
        current = entries[task["id"]]
        if current["status"] != "running":
            continue
        attempt = current["attempts"][-1]
        info = api.status(attempt["job_id"])
        if info["status"] in ACTIVE:
            if task["timeout_seconds"] and time.time() >= attempt["submitted_at"] + task["timeout_seconds"]:
                try:
                    api.cancel(attempt["job_id"])
                    attempt["timed_out"] = True
                except ValueError:
                    pass
            continue
        current["receipt"] = api.receipt(attempt["job_id"])
        attempt["status"] = info["status"]
        if info["status"] == "success":
            required = task.get("require_admission")
            result = current["receipt"].get("result") or {}
            actual = result.get("admission_state")
            if required and actual != required:
                current.update(status="blocked",reason="research admission requirement not met",
                               admission={"required":required,"actual":actual})
            else:
                current["status"] = "success"
        elif info["status"] == "cancelled" and not attempt.get("timed_out"):
            current["status"] = "cancelled"
        else:
            current["status"] = "pending" if len(current["attempts"]) <= task["retries"] else "failed"
        changed = True
    if plan.get("not_before") and time.time() < _clock(plan["not_before"]):
        return changed
    budget = plan["resources"]
    for task in plan["tasks"]:
        identifier = task["id"]
        current = entries[identifier]
        if current["status"] != "pending":
            continue
        deps = [entries[i]["status"] for i in task["after"]]
        if any(dep in TERMINAL and dep != "success" for dep in deps):
            current.update(status="blocked",reason="dependency did not succeed")
            changed = True
            continue
        if (any(dep != "success" for dep in deps)
                or sum(e["status"]=="running" for e in entries.values()) >= budget["max_inflight"]
                or psutil.virtual_memory().available < budget["min_available_ram_mb"] * 1024**2):
            continue
        number = len(current["attempts"]) + 1
        key = f"{state['batch_id']}/{identifier}/{number}"
        # Persist earlier terminal states before a restart can allocate another attempt.
        atomic_json(path,state)
        try:
            params = _bind(task["params"],entries)
            evaluation = params.get('ml_evaluation')
            if task['retries'] and isinstance(evaluation,dict) and evaluation.get('stage') == 'final_holdout':
                raise ValueError('Final holdout tasks cannot be retried automatically')
            device={'device':task['device']} if 'device' in task else {}
            job = api.submit(task["kind"],params,key=key,cpu_threads=budget["cpu_threads"],**device)
        except JobBusy:
            continue
        except (ValueError, AssertionError, KeyError, TypeError) as error:
            current.update(status="failed",reason=str(error))
            current["attempts"].append({"key":key,"status":"rejected"})
        else:
            current.update(status="running")
            current["attempts"].append({"key":key,"job_id":job["id"],
                                        "submitted_at":_clock(job["created"]),"status":"submitted"})
        atomic_json(path,state)
        changed = True
    return changed
