"""Guarded zero-feedback RD proposal research. Only historical diagnostics."""
import argparse, datetime as dt, itertools, json, os, runpy, subprocess, sys, tempfile, uuid
from pathlib import Path
import rd_astra_backend as a

P=Path(__file__).resolve().parent
Q=Path(r"F:\量化git项目\qlib\local\research_cli.py")
D=Path(r"D:\Qlib研究续算_20261127\round12_us_equity\sector_iterations\provider")
BASE=Path(r"D:\Qlib研究续算_20261127\rdagent_alpha38\mine.py")
UTC=dt.timezone.utc
def now():return dt.datetime.now(UTC).isoformat()
def save(path,data):
    temp=path.with_name(path.name+"."+uuid.uuid4().hex+".tmp")
    temp.write_text(json.dumps(data,allow_nan=False,indent=2),encoding="utf-8")
    os.replace(temp,path)
def workbench():
    gate=subprocess.check_output([sys.executable,"-B",str(Q),"capabilities"],text=True,encoding="utf-8",timeout=20)
    k=json.loads(gate).get("kinds",[])
    if not {"research_review","strategy_validation","backtest"}<=set(k):
        raise RuntimeError("Workbench review capability missing")
    return {"checked":"Workbench CLI capabilities","native_account_receipt":False,"pit_admission":"not reviewed"}
def data():
    cal=D/"calendars"/"day.txt"
    universe=D/"instruments"/"all.txt"
    if not cal.is_file() or not universe.is_file():
        raise RuntimeError("Qlib provider unavailable")
    dates=[x.strip() for x in cal.read_text(encoding="utf-8-sig").splitlines() if x.strip()]
    names={x.split()[0] for x in universe.read_text(encoding="utf-8-sig").splitlines() if x.strip()}
    if len(names)!=38 or "QQQ" not in names or not dates or dates!=sorted(set(dates)):
        raise RuntimeError("Unexpected research universe or calendar")
    return {"names":len(names),"calendar_range":[dates[0],dates[-1]],
            "data_through":"2025-12-31","permission":"existing local research only",
            "point_in_time":False,"fresh_holdout":False,"admission":"historical_diagnostic_only"}
def check(quota):
    if not quota.get("allow"): raise RuntimeError("quota_closed:"+str(quota.get("reason")))
def history():
    for path in (P/"runs").glob("astra_*/*_candidate.json"):
        if path.is_file() and path.stat().st_size<8192:
            try:
                c=json.loads(path.read_text(encoding="utf-8"))
                yield (c["mode"],c["expr"].replace(" ",""),c["direction"])
            except (ValueError,KeyError,AttributeError,TypeError):
                continue
def prior_review(report):
    samples=report["metrics"]
    old={cost:results["historical_replay"] for cost,results in samples.items()}
    annuals={cost:{"ann_return":v["ann_return"],"max_drawdown":v["max_drawdown"],
                   "realized_beta":v["qqq_realized_beta"],"annual_turnover":v["annual_turnover"]}
             for cost,v in old.items()}
    stress=annuals["double_cost"]
    if stress["max_drawdown"] is None or stress["max_drawdown"] > .20:
        verdict="reject_drawdown"
    elif stress["ann_return"] is None or stress["ann_return"]<=0:
        verdict="reject_cost_adjusted_return"
    else:
        verdict="diagnostic_only_no_fresh_holdout"
    daru = report.get("daru_validation") or {"required": True, "status": "missing", "admission_state": "blocked"}
    return {"historical_diagnostic": annuals, "historical_decision": verdict,
            "decision": "blocked_daru_admission", "accepted": False, "daru_validation": daru}


def round_status(candidates):
    if any("daru_validation" in candidate for candidate in candidates.values()):
        return "blocked_daru_admission"
    return "no_new_candidate_replayed"
def cli():
    parser=argparse.ArgumentParser()
    group=parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--check",action="store_true")
    group.add_argument("--review-first",action="store_true")
    group.add_argument("--run",action="store_true")
    parser.add_argument("--legacy-independent",action="store_true")
    parser.add_argument("--mode",choices=("trend","neutral"),default="trend")
    parser.add_argument("--max-rounds",type=int,choices=range(1,6),default=2)
    parser.add_argument("--ignore-local-quota-threshold",action="store_true")
    args=parser.parse_args()
    if args.run and not args.legacy_independent:
        command = [sys.executable, "-B", str(P/"rd_iterative_research.py"),
                   "--mode", args.mode, "--max-rounds", str(args.max_rounds)]
        if args.ignore_local_quota_threshold:
            command.append("--ignore-local-quota-threshold")
        return subprocess.call(command)
    info={"at":now(),"workflow":workbench(),"data":data(),
          "model":a.MODEL,"local_feedback_to_model":False,"orders":False}
    if args.check:
        print(json.dumps(info));return 0
    if args.review_first:
        root=P/"runs"/"astra_first_20261205_143053"
        info["candidates"]={mode:prior_review(json.loads((root/(mode+"_report.json")).read_text(encoding="utf-8"))) for mode in ("trend","neutral")}
        save(root/"workflow_review.json",info)
        print(json.dumps(info));return 0
    lock=P/"runs"/".astra_guarded.lock"
    try:
        fd=os.open(lock,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    except FileExistsError:
        print(json.dumps({"status":"blocked","reason":"another_run_or_manual_lock_review"}));return 3
    with os.fdopen(fd,"w") as f:f.write(str(os.getpid()))
    run=P/"runs"/("astra_guarded_"+dt.datetime.now().strftime("%Y%m%d_%H%M%S")+"_"+uuid.uuid4().hex[:6])
    try:
        seen=set(history())
        validate=runpy.run_path(str(BASE))["check_expr"]
        classify=a.supervision.load_gate()["quota_gate"]
        with tempfile.TemporaryDirectory(prefix="rd_blank_",ignore_cleanup_errors=True) as blank:
            wire=a.Wire(a.supervision.EXE,Path.home()/".codex",blank)
            try:
                a.start(wire)
                meta=a.metadata(wire,classify)
                check(meta["quota"])
                if not meta["model_found"]:raise RuntimeError("Astra roster unavailable")
                run.mkdir()
                info["quota_preflight"]=meta["quota"]
                info["candidates"]={}
                save(run/"workflow_receipt.json",info)
                for mode in ("trend","neutral"):
                    check(classify(a.get(wire,"account/rateLimits/read")))
                    c=a.proposal(wire,classify,Path(blank),mode)
                    c["expr"]=validate(c["expr"])
                    key=(mode,c["expr"].replace(" ",""),c["direction"])
                    if key in seen:
                        info["candidates"][mode]={"decision":"duplicate_local_candidate"}
                        save(run/"workflow_receipt.json",info)
                        continue
                    seen.add(key)
                    cp=run/(mode+"_candidate.json"); weights=run/(mode+"_weights.csv"); report=run/(mode+"_report.json")
                    save(cp,c)
                    check(classify(a.get(wire,"account/rateLimits/read")))
                    with (run/(mode+"_replay.log")).open("w",encoding="utf-8") as log:
                        for command in (
                            [str(P/"research_candidate.py"),str(cp),"--out",str(weights)],
                            [str(P/"research_replay.py"),"--weights",str(weights),"--mode",mode,"--rebalance","5","--fee","0.0015","--borrow","0.03","--out",str(report)]
                        ):
                            subprocess.run([sys.executable,"-B",*command],stdout=log,stderr=subprocess.STDOUT,check=True,timeout=240)
                    info["candidates"][mode]=prior_review(json.loads(report.read_text(encoding="utf-8")))
                    save(run/"workflow_receipt.json",info)
                info["status"]=round_status(info["candidates"])
                info["quota_end"]=classify(a.get(wire,"account/rateLimits/read"))
            finally:wire.close()
        save(run/"workflow_receipt.json",info)
        print(json.dumps(info));return 0
    except (RuntimeError,TimeoutError,ValueError,subprocess.SubprocessError) as e:
        info["status"]="blocked"
        info["reason"]=str(e).splitlines()[0][:180]
        if run.is_dir():save(run/"workflow_receipt.json",info)
        print(json.dumps(info));return 2
    finally:
        lock.unlink(missing_ok=True)
if __name__=="__main__":sys.exit(cli())
