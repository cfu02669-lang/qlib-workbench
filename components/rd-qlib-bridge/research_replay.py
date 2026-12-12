"""Offline handoff from a validated RD candidate's close-time target weights to Qlib.
No model calls, exchange orders, or data downloads. Old historical windows are diagnostic only.
"""
import argparse
import hashlib
import json
from pathlib import Path
import runpy
import subprocess
import sys

import numpy as np
import pandas as pd

ROOT = Path(r"D:\Qlib研究续算_20261127")
DATA = ROOT / "round12_us_equity" / "sector_iterations"
ENGINE = ROOT / "cta_neutral_research" / "phase0.py"
BRIDGE = Path(__file__).resolve().parent
RUNS = BRIDGE / "runs"
WORKBENCH = BRIDGE.parent / "qlib" / "local" / "research_cli.py"

def validate_table(frame, op, mode):
    if frame.empty or frame.columns.has_duplicates or not frame.index.is_unique:
        raise ValueError("Empty or duplicate weights")
    if not frame.index.is_monotonic_increasing or not frame.index.isin(op.index).all():
        raise ValueError("Weights must be indexed by ordered Qlib signal dates")
    if set(frame.columns) - set(op.columns):
        raise ValueError("Unknown symbol in candidate")
    w = frame.to_numpy(dtype=float)
    if not np.isfinite(w).all() or np.max(np.abs(w)) > .08+1e-10:
        raise ValueError("Missing/invalid weight or per-name cap exceeded")
    if (np.abs(w).sum(axis=1) > .80+1e-10).any():
        raise ValueError("Gross cap exceeded")
    if mode == "trend" and (w < -1e-10).any():
        raise ValueError("Trend input is only for a cash-stock long-only book")
    if mode == "neutral" and ((np.abs(w.sum(axis=1)) > 1e-6).any() or not (w>0).any() or not (w<0).any()):
        raise ValueError("Market-neutral dataset requires both legs and near-zero net exposure")
    return frame.reindex(index=op.index, columns=op.columns, fill_value=0.0)

def read_weights(path):
    # Read with a checked header: pandas otherwise auto-renames duplicates.
    import csv
    with path.open(encoding="utf-8-sig", newline="") as f:
        header = next(csv.reader(f), [])
    if not header or header[0] != "date" or len(set(header)) != len(header):
        raise ValueError("Expected date followed by unique symbol columns")
    frame = pd.read_csv(path, index_col="date")
    frame.index = pd.DatetimeIndex(pd.to_datetime(frame.index, format="%Y-%m-%d", errors="raise"))
    return frame

def clean_value(v):
    if isinstance(v, dict):
        return {k:clean_value(x) for k,x in v.items()}
    if isinstance(v,(float,np.floating)) and not np.isfinite(v):
        return None
    return v

def run_daru(panel, baseline, report_path, splits):
    output = report_path.with_name(report_path.stem + "_daru")
    output.mkdir()
    ledger = output / "net_returns.csv"
    panel.to_csv(ledger, index_label="date", float_format="%.17g")
    checksum = hashlib.sha256(ledger.read_bytes()).hexdigest()
    request = {
        "mode": "rd_shadow", "returns_panel": ledger.resolve().relative_to(RUNS.resolve()).as_posix(),
        "returns_sha256": checksum, "baseline": baseline,
        "development_end": f'{splits["development"][1]}-12-31',
        "historical_start": f'{splits["historical_replay"][0]}-01-01',
    }
    plan = {"schema_version": 1, "tasks": [{"id": "daru", "kind": "strategy_validation",
                                            "params": request, "timeout_seconds": 120}]}
    config = output / "request_plan.json"
    config.write_text(json.dumps(plan, indent=2), encoding="utf-8")
    with (output / "runner.log").open("w", encoding="utf-8") as log:
        subprocess.run([sys.executable, "-B", str(WORKBENCH), "batch", str(config), str(output / "runner")],
                       stdout=log, stderr=subprocess.STDOUT, check=True, timeout=155)
    state = json.loads((output / "runner" / "state.json").read_text(encoding="utf-8"))
    receipt = state["tasks"]["daru"]["receipt"]
    result = receipt["result"]
    if (state["status"] != "success" or result.get("engine") != "Daru"
            or result.get("returns_sha256") != checksum
            or result.get("checks", {}).get("paired_stationary", {}).get("status") != "completed"
            or result.get("admission_state") != "blocked"):
        raise ValueError("Daru returned an invalid shadow-account validation receipt")
    return {"required": True, "status": "partial", "admission_state": result["admission_state"],
            "job_id": state["tasks"]["daru"]["attempts"][-1]["job_id"],
            "runner_state": str(output / "runner" / "state.json"), "returns_sha256": checksum,
            "checks": result["checks"]}


def self_test():
    dates = pd.to_datetime(["2025-01-06","2025-01-07","2025-01-08"])
    op = pd.DataFrame(100.,index=dates,columns=["AAA","BBB","QQQ"])
    weights = pd.DataFrame({"AAA":[.04],"BBB":[-.04]},index=dates[:1])
    aligned = validate_table(weights, op, "neutral")
    assert aligned.loc[dates[0],"AAA"]==.04 and aligned.loc[dates[1]].abs().sum()==0
    for f,m in [(weights,"trend"),(weights.assign(BBB=0),"neutral"),(weights.assign(WRONG=0),"neutral"),(weights.assign(AAA=.12),"neutral")]:
        try:
            validate_table(f,op,m)
        except ValueError:
            continue
        raise AssertionError("invalid weights accepted")
    print("PASS: synthetic trend and neutral handoff constraints; no model or research data.")

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--self-test",action="store_true")
    p.add_argument("--weights",type=Path)
    p.add_argument("--mode",choices=["trend","neutral"])
    p.add_argument("--rebalance",type=int,choices=range(3,21))
    p.add_argument("--fee",type=float)
    p.add_argument("--borrow",type=float)
    p.add_argument("--out",type=Path)
    a=p.parse_args()
    if a.self_test:
        self_test()
        return
    if None in (a.weights,a.mode,a.rebalance,a.fee,a.borrow,a.out):
        p.error("required: --weights --mode --rebalance --fee --borrow --out")
    if not (0 <= a.fee <= .05 and 0 <= a.borrow <= 1):
        p.error("invalid explicit cost assumptions")
    a.out = a.out.resolve()
    if a.out.exists() or not a.out.is_relative_to(RUNS.resolve()):
        p.error("report must be a new file under the RD runs directory")
    lib=runpy.run_path(str(ENGINE))
    g,(op,close,vol),bars=lib["load"](DATA)
    frame=read_weights(a.weights)
    w=validate_table(frame,op,a.mode)
    # Require targets on every rebalance close; absent dates must never silently become cash.
    ix=np.flatnonzero(op.index>=pd.Timestamp("2017-01-01"))
    signal_indices=ix[:-1:a.rebalance]-1
    if not op.index[signal_indices].isin(frame.index).all():
        raise ValueError("Missing explicit target row on one or more rebalance signal dates")
    benchmark=op.QQQ.pct_change(fill_method=None)
    metrics={}
    net_returns={}
    for name, scale in (("base",1),("double_cost",2)):
        result=lib["sim"](op,w,a.rebalance,a.fee*scale,a.borrow*scale)
        net_returns[name] = result["r"]
        metrics[name]={k:lib["summarize"](result.loc[s:e],benchmark)
                       for k,(s,e) in lib["SPLITS"].items()}
    baseline = "uninvested_cash"
    comparator = pd.Series(0.0, index=net_returns["base"].index)
    if a.mode == "trend":
        baseline = "exposure_matched_qqq"
        targets = w * 0.0
        targets["QQQ"] = w.sum(axis=1)
        comparator = lib["sim"](op, targets, a.rebalance, a.fee, 0.0)["r"]
    ledger = pd.DataFrame({"baseline": comparator, **net_returns})
    report={"status":"historical_diagnostic_only", "mode":a.mode, "provider_rows":bars,
            "targets_sha256": hashlib.sha256(a.weights.read_bytes()).hexdigest(),
            "rebalance_sessions":a.rebalance, "base_cost":{"per_side":a.fee,"annual_short":a.borrow},
            "metrics":clean_value(metrics), "accepted_for_trading":False,
            "limitations":["No unused holdout in this dataset","Exposure checks apply to target weights, not live fills",
             "No Binance trade replay or actual funding","Candidate score provenance and causality must be audited separately"]}
    try:
        report["daru_validation"] = run_daru(ledger, baseline, a.out, lib["SPLITS"])
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        report["status"] = "daru_validation_failed"
        report["daru_validation"] = {"required": True, "status": "failed", "admission_state": "blocked",
                                     "error_type": type(error).__name__}
        with a.out.open("x", encoding="utf-8") as f:
            json.dump(report, f, allow_nan=False, indent=2)
        raise
    with a.out.open("x",encoding="utf-8") as f:
        json.dump(report,f,allow_nan=False,indent=2)
    print("Historical replay and available Daru checks recorded. Research admission is blocked.")

if __name__=="__main__":
    main()
