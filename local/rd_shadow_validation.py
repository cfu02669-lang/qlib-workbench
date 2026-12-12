"""Daru checks that can be supported by an RD shadow-account returns ledger."""
import hashlib
import io
from pathlib import Path
import re

import numpy as np
import pandas as pd

from research_protocol import paired_stationary

BRIDGE_RUNS = Path(__file__).resolve().parents[2] / "RD-Agent_Qlib_研究对接" / "runs"
COLUMNS = ["baseline", "base", "double_cost"]
BLOCKED = {
    "native_account_parity": "Native Qlib orders, fills and daily accounts are absent.",
    "execution_stress": "Native order and fill evidence for slippage, delay, capacity and partial fills is absent.",
    "selection_bias": "A complete frozen candidate family is absent. DSR, PBO and Reality Check were not run.",
    "point_in_time": "Historical universe and information availability have not been certified.",
    "forward_validation": "No unused forward window exists in the replay ledger.",
}


def normalize_shadow(request):
    from strategy_validation import bounded_int

    relative = request["returns_panel"]
    path = Path(relative)
    if path.is_absolute() or ".." in path.parts or path.name != "net_returns.csv":
        raise ValueError("Expected a relative RD net_returns.csv path")
    checksum = request["returns_sha256"]
    if not re.fullmatch(r"[a-f0-9]{64}", checksum):
        raise ValueError("Expected SHA-256 for the input ledger")
    baseline = request["baseline"]
    if baseline not in ("exposure_matched_qqq", "uninvested_cash"):
        raise ValueError("Unknown RD benchmark")
    dates = request["development_end"], request["historical_start"]
    from datetime import date
    development_end, historical_start = (date.fromisoformat(value).isoformat() for value in dates)
    if development_end >= historical_start:
        raise ValueError("Historical replay must follow development")
    return {"mode": "rd_shadow", "returns_panel": path.as_posix(), "returns_sha256": checksum,
            "baseline": baseline, "development_end": development_end, "historical_start": historical_start,
            "bootstrap_runs": bounded_int(request.get("bootstrap_runs", 5000), "Bootstrap", 1, 10000),
            "bootstrap_block": bounded_int(request.get("bootstrap_block", 10), "Block length", 1, 250),
            "seed": bounded_int(request.get("seed", 42), "Seed", 0, 2**32 - 1)}


def audit_shadow(request, out):
    source = (BRIDGE_RUNS / request["returns_panel"]).resolve()
    if not source.is_relative_to(BRIDGE_RUNS.resolve()) or source.stat().st_size > 5_000_000:
        raise ValueError("RD returns ledger is outside the allowed directory or exceeds the size limit")
    content = source.read_bytes()
    if hashlib.sha256(content).hexdigest() != request["returns_sha256"]:
        raise ValueError("RD returns ledger changed after submission")
    panel = pd.read_csv(io.BytesIO(content), index_col="date")
    panel.index = pd.to_datetime(panel.index, format="%Y-%m-%d", errors="raise")
    if (list(panel) != COLUMNS or panel.index.hasnans or not panel.index.is_unique
            or not panel.index.is_monotonic_increasing or not np.isfinite(panel.to_numpy(dtype=float)).all()
            or (panel <= -1).any().any()):
        raise ValueError("Expected complete, chronological daily net returns for all RD scenarios")
    windows = {"development": panel.loc[:request["development_end"]],
               "historical_replay": panel.loc[request["historical_start"]:]}
    bootstrap = {"runs": request["bootstrap_runs"], "block": request["bootstrap_block"], "seed": request["seed"]}
    if min(map(len, windows.values())) < max(30, bootstrap["block"]):
        raise ValueError("Insufficient observations for the planned paired tests")
    result = {
        "mode": "rd_shadow", "engine": "Daru", "admission_state": "blocked",
        "native_account": False, "independent": False, "baseline": request["baseline"],
        "returns_sha256": request["returns_sha256"], "returns": "net_returns.csv",
        "checks": {"paired_stationary": {"status": "completed"}, "cost_scenarios": {"status": "completed"},
                   **{name: {"status": "blocked", "reason": reason} for name, reason in BLOCKED.items()}},
        "windows": {},
    }
    for name, window in windows.items():
        result["windows"][name] = {
            "start": window.index[0].date().isoformat(), "end": window.index[-1].date().isoformat(),
            "paired_stationary": paired_stationary(window, baseline="baseline", candidate_ids=["base"], **bootstrap),
            "cumulative_net_return": (window.add(1).prod().sub(1)).to_dict(),
        }
    (out / "net_returns.csv").write_bytes(content)
    return result
