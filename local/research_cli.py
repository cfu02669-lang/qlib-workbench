"""Headless CLI for the public Qlib Workbench task API."""
import argparse
import json
from pathlib import Path
import sys

from storage import atomic_json, json_value
from workbench_api import RESEARCH_KINDS, Workbench, capabilities, describe


def emit(value, *, stream=sys.stdout):
    print(json.dumps(json_value(value), ensure_ascii=False, indent=2, allow_nan=False), file=stream, flush=True)


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve")
    serve.add_argument("--port", type=int, default=8765)
    run = sub.add_parser("run")
    run.add_argument("kind", choices=RESEARCH_KINDS)
    run.add_argument("request", type=Path)
    run.add_argument("--key", help="idempotency key")
    run.add_argument("--cpu-threads", type=int)
    run.add_argument('--device',choices=('cpu','cuda'),default='cpu')
    run.add_argument("--timeout", type=float)
    mode = run.add_mutually_exclusive_group()
    mode.add_argument("--detach", action="store_true")
    mode.add_argument("--receipt", action="store_true", help="emit exactly one structured receipt")
    for name in ("events","status","receipt","cancel"):
        command = sub.add_parser(name)
        command.add_argument("run_id")
    sub.add_parser('capabilities')
    schema = sub.add_parser('describe')
    schema.add_argument('kind',choices=RESEARCH_KINDS)
    preview = sub.add_parser('preflight')
    preview.add_argument('kind',choices=RESEARCH_KINDS)
    preview.add_argument('request',type=Path)
    sub.add_parser("health")
    history = sub.add_parser("research-history")
    history.add_argument("--limit",type=int,default=20)
    for name in ("batch","resume","portable"):
        command = sub.add_parser(name)
        command.add_argument("path", type=Path)
        if name == "batch":
            command.add_argument("directory", type=Path)
        if name == "portable":
            command.add_argument("output", type=Path)
        else:
            command.add_argument("--once", action="store_true", help="process one scheduler tick")
    forward = sub.add_parser("freeze-forward")
    forward.add_argument("strategy")
    forward.add_argument("artifact", type=Path)
    forward.add_argument("--signal-at", required=True)
    forward.add_argument("--trade-after", required=True)
    forward.add_argument("--snapshot", required=True)
    args = parser.parse_args()
    if args.command == "serve":
        import subprocess
        script = Path(__file__).resolve().parent / "web" / "server.py"
        return subprocess.call([sys.executable,str(script),"--port",str(args.port)])
    if args.command == 'describe':
        emit(describe(args.kind))
        return 0
    if args.command == 'preflight':
        emit(Workbench().preflight(args.kind,load(args.request)))
        return 0
    if args.command == "capabilities":
        emit(capabilities())
        return 0
    if args.command in {"batch","resume","portable"}:
        from research_runner import portable_plan, run_batch
        if args.command == "portable":
            if args.output.exists():
                raise ValueError("Portable output already exists")
            result = portable_plan(load(args.path))
            atomic_json(args.output,result)
            emit(result)
            return 0
        directory = args.path if args.command == "resume" else args.directory
        plan = load(directory/"plan.json" if args.command == "resume" else args.path)
        result = run_batch(plan,directory,once=args.once)
        emit(result)
        return int(result["status"] == "failed")
    if args.command == "research-history":
        from rd_records import StudyHistory
        emit(StudyHistory().recent(args.limit))
        return 0
    if args.command == "events":
        from experiment_tracker import ExperimentTracker
        emit(ExperimentTracker().events(args.run_id))
        return 0
    if args.command == "freeze-forward":
        from experiment_tracker import ExperimentTracker
        from research_protocol import freeze_forward_signal
        emit(freeze_forward_signal(ExperimentTracker().path,args.strategy,args.artifact,
                                   signal_at=args.signal_at,trade_after=args.trade_after,
                                   source_snapshot=args.snapshot))
        return 0
    api = Workbench()
    if args.command in {"status","receipt","cancel"}:
        result = api.receipt(args.run_id,events=True) if args.command=="receipt" else getattr(api,args.command)(args.run_id)
        emit(result)
        return 0
    if args.command == "health":
        emit(api.health())
        return 0
    started = api.submit(args.kind,load(args.request),key=args.key,cpu_threads=args.cpu_threads,device=args.device)
    identifier = started["id"]
    if args.detach:
        emit(started)
        return 0
    if not args.receipt:
        print(json.dumps({"id":identifier,"directory":str(api.jobs/identifier)},ensure_ascii=False),flush=True)
    result = api.wait(identifier,timeout=args.timeout)
    emit(result if args.receipt else result["job"])
    return int(result["job"]["status"] != "success")


if __name__ == "__main__":
    from job_manager import JobBusy
    try:
        raise SystemExit(main())
    except JobBusy as error:
        emit({"error":"busy","detail":str(error)},stream=sys.stderr)
        raise SystemExit(75) from None
    except TimeoutError as error:
        emit({"error":"timeout","detail":str(error)},stream=sys.stderr)
        raise SystemExit(124) from None
    except (OSError, ValueError, AssertionError, KeyError, TypeError) as error:
        emit({"error":"request_failed","detail":str(error)},stream=sys.stderr)
        raise SystemExit(2) from None
