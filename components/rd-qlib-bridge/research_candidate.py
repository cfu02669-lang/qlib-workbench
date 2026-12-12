"""Convert a local RD candidate JSON to checked Qlib target CSV. No model/network."""
import argparse
import hashlib
import json
from pathlib import Path
import runpy
import numpy as np
import pandas as pd

ROOT=Path(r"D:\Qlib研究续算_20261127")
DATA=ROOT/"round12_us_equity"/"sector_iterations"
MINE=ROOT/"rdagent_alpha38"/"mine.py"
ENGINE=ROOT/"cta_neutral_research"/"phase0.py"

def construct(score, close, groups, mode, beta=None, threshold=0.0):
    cols=sorted(s for k, names in groups.items() if k!="index" for s in names)
    score=score[cols].replace([np.inf,-np.inf],np.nan)
    valid=close[cols].gt(0)
    if mode=="trend":
        positive=score.gt(threshold)&valid
        count=positive.sum(axis=1)
        return positive.mul((.75/count.replace(0,np.nan)).clip(upper=.08).fillna(0),axis=0)
    beta=beta[cols]
    matrix=np.array([[float(s in names) for names in groups.values()] for s in cols])
    out=pd.DataFrame(0.,index=score.index,columns=cols)
    for dt in score.index:
        raw=score.loc[dt].to_numpy()
        b=beta.loc[dt].to_numpy()
        ok=np.isfinite(raw)&np.isfinite(b)&valid.loc[dt].to_numpy()
        if ok.sum()<18:
            continue
        x=np.column_stack([matrix[ok],b[ok]])
        ranked=pd.Series(raw[ok]).rank(method="average",pct=True).to_numpy()
        h=ranked-x@np.linalg.lstsq(x,ranked,rcond=None)[0]
        if np.abs(h).sum()<1e-10:
            continue
        h*=min(.8/np.abs(h).sum(), .08/np.abs(h).max())
        if np.max(np.abs(h@x))>1e-8:
            raise RuntimeError("Neutrality projection failed")
        out.loc[dt,np.array(cols)[ok]]=h
    return out

def main():
    a=argparse.ArgumentParser(description=__doc__)
    a.add_argument("candidate",type=Path)
    a.add_argument("--out",type=Path,required=True)
    o=a.parse_args()
    if o.candidate.stat().st_size>4096:
        a.error("candidate too large")
    c=json.loads(o.candidate.read_text(encoding="utf-8-sig"))
    required={"mode","expr","direction"}
    if not isinstance(c,dict) or not required<=c.keys() or not c.keys()<=required|{"threshold"}:
        a.error("expected {mode,expr,direction[,threshold]}")
    mode=c["mode"]
    if mode not in ("trend","neutral") or type(c["direction"])!=int or c["direction"] not in (-1,1):
        a.error("invalid mode or direction")
    if "threshold" in c and (mode!="trend" or type(c["threshold"]) not in (int,float) or not np.isfinite(c["threshold"])):
        a.error("invalid threshold")
    mine=runpy.run_path(str(MINE))
    expr=mine["check_expr"](c["expr"])
    eng=runpy.run_path(str(ENGINE))
    groups,(_,close,_),_=eng["load"](DATA)
    syms=mine["pool_from"](DATA)
    feature=mine["panel"](syms,[expr]).iloc[:,0].unstack("instrument").reindex_like(close)
    score=feature*c["direction"]
    beta=None
    if mode=="neutral":
        returns=close.pct_change(fill_method=None)
        beta=eng["beta_frame"](returns,returns.QQQ)
    out=construct(score,close,groups,mode,beta,c.get("threshold",0.))
    if not np.isfinite(out.to_numpy()).all() or out.abs().to_numpy().max()>.080000001:
        raise RuntimeError("Invalid target weights")
    if mode=="neutral" and out.sum(axis=1).abs().max()>1e-8:
        raise RuntimeError("Neutral book not flat")
    with o.out.open("x",encoding="utf-8",newline="") as f:
        out.to_csv(f,index_label="date",date_format="%Y-%m-%d",float_format="%.16g")
    print(json.dumps({"mode":mode,"candidate_hash":hashlib.sha256(expr.encode()).hexdigest(),"rows":len(out),"names":len(out.columns),"nonflat_dates":int(out.abs().sum(axis=1).gt(0).sum())}))

if __name__=="__main__":
    main()
