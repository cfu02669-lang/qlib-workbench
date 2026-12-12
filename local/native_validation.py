"""Daru statistics on the same native Qlib account used to create the reference."""
from pathlib import Path

import numpy as np
import pandas as pd

from experiment_tracker import ExperimentTracker
from research_protocol import paired_stationary
from storage import atomic_json, read_object

SCENARIOS = (1, 2, 3)


def run_native_cost(request, output, reference):
    from run_dual_ma import execute
    from snapshots import load_snapshot

    output, reference = Path(output), Path(reference)
    summary = read_object(reference / "summary.json")
    snapshot = load_snapshot(reference, request["run_id"])
    if not summary.get("code_sha256") or not summary.get("ledger_complete"):
        raise ValueError("Native replay requires a complete account and hash-verified strategy snapshot")
    settings = snapshot["settings"]
    required = {"provider", "start", "end", "cash", "open_cost", "close_cost", "min_cost"}
    if not required <= settings.keys():
        raise ValueError("The original account configuration is incomplete")
    original = pd.read_csv(reference / "report.csv", index_col=0, parse_dates=True)
    tracker = ExperimentTracker()
    series, scenarios = {}, {}
    for multiple in SCENARIOS:
        label = f"fee_x{multiple}"
        out = output / label
        with tracker.attempt("native_cost_scenario", {"source": request["run_id"], "fee_multiple": multiple},
                             parent=output.name, candidate_ids=[label]) as attempt:
            result = execute(settings, str(reference / "strategy.py"), str(out), fee_multiple=multiple)
            path = out / "report.csv"
            ledger = pd.read_csv(path, index_col=0, parse_dates=True)
            tracker.artifact(attempt, "native_cost_scenario", "native_account", path)
            if multiple == 1:
                columns = ["return", "cost", "account"]
                diffs = {"dates_match": original.index.equals(ledger.index),
                         "catalog_match": bool(summary.get("data_catalog_id")) and
                         summary["data_catalog_id"] == result.get("data_catalog_id"),
                         "strategy_hash_match": summary["code_sha256"] == result.get("code_sha256")}
                if diffs["dates_match"]:
                    diffs["max_absolute_error"] = {column: float(
                        (original[column] - ledger[column]).abs().max()) for column in columns}
                matched = (all(diffs[key] for key in ("dates_match", "catalog_match", "strategy_hash_match"))
                           and np.allclose(original[columns], ledger[columns], rtol=1e-10, atol=1e-10))
                atomic_json(output / "baseline_reconciliation.json", {**diffs, "matched": matched})
                if not matched:
                    raise ValueError("Native baseline differs from the archived account. See baseline_reconciliation.json.")
            elif not ledger.index.equals(original.index):
                raise ValueError("Native cost scenario changed the trading calendar")
            series[label] = ledger["return"] - ledger["cost"]
            scenarios[label] = {"fee_multiple": multiple, "summary": f"{label}/summary.json",
                            "ledger": f"{label}/report.csv",
                                "net_return": result["net_return"], "max_drawdown": result["max_drawdown"]}
    panel = pd.DataFrame(series)
    panel.to_csv(output / "net_returns.csv")
    diagnostics = paired_stationary(panel, baseline="fee_x1", candidate_ids=["fee_x2", "fee_x3"],
                                     runs=request["bootstrap_runs"], block=min(request["bootstrap_block"], len(panel)),
                                     seed=request["seed"])
    return {"mode": "native_cost", "engine": "qlib_native_account", "reference": request["run_id"],
            "baseline_reconciliation": "baseline_reconciliation.json", "returns": "net_returns.csv",
            "scenarios": scenarios, "paired_stationary": diagnostics,
            "scope": "fee sensitivity on the archived dates, not independent OOS evidence"}
