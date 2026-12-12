"""One isolated, no-feedback first-principles RD batch, with local weight dedup."""
import datetime as dt, hashlib, json, os, runpy, subprocess, sys, tempfile, uuid
from pathlib import Path
import rd_guarded_research as r
import rd_astra_backend as a

def run():
    home=r.P
    receipts=home/"runs"
    lock=receipts/".astra_guarded.lock"
    try: fd=os.open(lock,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    except FileExistsError:
        print("SAME_LOCK_BUSY")
        return 3
    with os.fdopen(fd,"w") as f:f.write(str(os.getpid()))
    root=None
    out={"at":r.now(),"mode":"fresh_first_principles","model":a.MODEL,"local_feedback_to_model":False,"candidates":{}}
    try:
        out["workflow"]=r.workbench()
        out["data"]=r.data()
        classify=a.supervision.load_gate()["quota_gate"]
        normal=runpy.run_path(str(r.BASE))["check_expr"]
        a.SCHEMA={**a.SCHEMA,"properties":{**a.SCHEMA["properties"],
            "hypothesis":{"type":"string"},"falsifier":{"type":"string"}},
            "required":a.SCHEMA["required"]+["hypothesis","falsifier"]}
        default=a.proposal_prompt
        a.proposal_prompt=lambda mode: default(mode)+(" Start from first principles without earlier proposals or feedback. "
            "State the causal market mechanism and one falsifiable prediction before choosing the formula. "
            "Propose an economically distinct mechanism, not just a different window or rescaling of ordinary "
            "price momentum or short-term return reversal. Ask whether volume or price-path shape conditions the effect, "
            "but choose any defensible independent mechanism. Keep the explanation to one sentence each in "
            "hypothesis and falsifier fields; they are required in the response schema.")
        with tempfile.TemporaryDirectory(prefix="rd_fresh_blank_",ignore_cleanup_errors=True) as blank:
            w=a.Wire(a.supervision.EXE,Path.home()/".codex",blank)
            try:
                a.start(w)
                meta=a.metadata(w,classify)
                out["quota_start"]=meta["quota"]
                print("PREFLIGHT",json.dumps(meta),flush=True)
                r.check(meta["quota"])
                if not meta["model_found"]: raise RuntimeError("Astra unavailable")
                root=receipts/("astra_fresh_"+dt.datetime.now().strftime("%Y%m%d_%H%M%S")+"_"+uuid.uuid4().hex[:6])
                root.mkdir()
                r.save(root/"workflow_receipt.json",out)
                for mode in ("trend","neutral"):
                    r.check(classify(a.get(w,"account/rateLimits/read")))
                    c=a.proposal(w,classify,Path(blank),mode)
                    hyp=c.pop("hypothesis"); falsifier=c.pop("falsifier")
                    if not all(isinstance(x,str) and 8<=len(x.strip())<=600 for x in (hyp,falsifier)):
                        out["candidates"][mode]={"decision":"invalid_research_explanation"}
                        r.save(root/"workflow_receipt.json",out)
                        continue
                    try:c["expr"]=normal(c["expr"])
                    except (ValueError,SyntaxError):
                        out["candidates"][mode]={"decision":"invalid_candidate_expression","hypothesis":hyp,"falsifier":falsifier}
                        r.save(root/"workflow_receipt.json",out)
                        continue
                    cp=root/(mode+"_candidate.json"); weights=root/(mode+"_weights.csv"); report=root/(mode+"_report.json")
                    r.save(cp,c)
                    out["candidates"][mode]={"hypothesis":hyp,"falsifier":falsifier,"decision":"candidate_generated"}
                    r.save(root/"workflow_receipt.json",out)
                    r.check(classify(a.get(w,"account/rateLimits/read")))
                    with (root/(mode+"_replay.log")).open("w",encoding="utf-8") as log:
                        subprocess.run([sys.executable,"-B",str(home/"research_candidate.py"),str(cp),"--out",str(weights)],stdout=log,stderr=subprocess.STDOUT,check=True,timeout=90)
                        fingerprint=hashlib.sha256(weights.read_bytes()).hexdigest()
                        duplicate=next((old.parent.name for old in receipts.glob("astra_*/*_weights.csv") if old.parent!=root and old.name==weights.name and old.is_file() and hashlib.sha256(old.read_bytes()).hexdigest()==fingerprint), None)
                        if duplicate:
                            result={"decision":"duplicate_target_weights","prior_run":duplicate}
                        else:
                            r.check(classify(a.get(w,"account/rateLimits/read")))
                            subprocess.run([sys.executable,"-B",str(home/"research_replay.py"),"--weights",str(weights),"--mode",mode,"--rebalance","5","--fee","0.0015","--borrow","0.03","--out",str(report)],stdout=log,stderr=subprocess.STDOUT,check=True,timeout=240)
                            result=r.prior_review(json.loads(report.read_text(encoding="utf-8")))
                    out["candidates"][mode].update(result,weights_sha256=fingerprint)
                    r.save(root/"workflow_receipt.json",out)
                out["quota_end"]=classify(a.get(w,"account/rateLimits/read"))
            finally:w.close()
        out["status"]=r.round_status(out["candidates"])
        out["run_dir"]=root.name
        r.save(root/"workflow_receipt.json",out)
        print(json.dumps(out),flush=True)
        return 0
    except Exception as e:
        out["status"]="blocked"
        out["reason"]=str(e).splitlines()[0][:180]
        if root is not None and root.is_dir():r.save(root/"workflow_receipt.json",out)
        print(json.dumps(out),flush=True)
        return 2
    finally:lock.unlink(missing_ok=True)
if __name__=="__main__":sys.exit(run())
