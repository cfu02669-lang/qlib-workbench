"""Evidence checks shared by native replay, CLI, GUI and grid research."""
from contextlib import closing
from pathlib import Path
import sqlite3

import numpy as np
import pandas as pd

from experiment_tracker import digest, identity, utc_now


def aware_timestamp(value):
    stamp = pd.Timestamp(value)
    if pd.isna(stamp) or stamp.tzinfo is None:
        raise ValueError("An explicit timezone is required for causal and forward records")
    return stamp.tz_convert("UTC")


def causal_timing(rows):
    """Validate availability <= signal <= decision < execution without inferring missing data."""
    checked, unknown, violations = 0, [], []
    fields = ("available_at", "signal_at", "decision_at", "executed_at")
    for position, row in enumerate(rows):
        missing = [key for key in fields if row.get(key) is None]
        if missing:
            unknown.append({"row": position, "missing": missing})
            continue
        try:
            available, signal, decision, execution = (aware_timestamp(row[key]) for key in fields)
        except (ValueError, TypeError, OverflowError):
            violations.append({"row": position, "reason": "invalid_or_naive_timestamp"})
            continue
        checked += 1
        if not available <= signal <= decision < execution:
            violations.append({"row": position, "reason": "noncausal_order"})
    status = "failed" if violations else "incomplete" if unknown or not checked else "verified"
    return {"status": status, "checked": checked, "unknown": unknown, "violations": violations,
            "vintage_verified": False}


def holm_fixed(pvalues, family_size):
    """Unavailable tests retain their place in the prespecified hypothesis family."""
    values = np.asarray(pvalues, dtype=float)
    if values.ndim != 1 or family_size < len(values) or np.isinf(values).any():
        raise ValueError("Invalid Holm family or p-values")
    valid = np.flatnonzero(np.isfinite(values))
    if np.any((values[valid] < 0) | (values[valid] > 1)):
        raise ValueError("p-values must be in [0, 1]")
    ordered = valid[np.argsort(values[valid], kind="stable")]
    adjusted = np.full(values.shape, np.nan)
    adjusted[ordered] = np.minimum(1, np.maximum.accumulate(values[ordered] * (family_size - np.arange(len(ordered)))))
    return adjusted


def paired_stationary(panel, *, baseline, candidate_ids, runs=1000, block=10, seed=42):
    """Use a common sequence of sampled dates for every fixed candidate-baseline contrast."""
    from strategy_validation import engine
    engine()
    from backtester.bootstrap import stationary_bootstrap

    if baseline in candidate_ids or len(set(candidate_ids)) != len(candidate_ids) or not candidate_ids:
        raise ValueError("Declare distinct alternatives and a separate baseline")
    if not panel.index.is_unique or not panel.index.is_monotonic_increasing:
        raise ValueError("Expected unique chronological observations")
    if baseline not in panel or not np.isfinite(panel[baseline]).all():
        raise ValueError("Baseline observations must be complete")
    if not 1 <= runs <= 10000 or not 1 <= block <= len(panel):
        raise ValueError("Invalid stationary bootstrap parameters")
    indices = stationary_bootstrap(np.arange(len(panel)), runs, block, seed).astype(np.int64)
    items = []
    for candidate in candidate_ids:
        row = {"candidate": candidate, "p_value": None}
        if candidate not in panel or not np.isfinite(panel[candidate]).all() or len(panel) < 30:
            row["status"] = "unavailable"
        else:
            delta = (panel[candidate] - panel[baseline]).to_numpy(dtype=float)
            estimate = float(delta.mean())
            sampled = delta[indices].mean(axis=1)
            row.update(status="descriptive_constant" if np.ptp(delta) == 0 else "tested",
                       mean_daily_difference=estimate, interval=np.quantile(sampled, [0.025, 0.975]).tolist())
            if row["status"] == "tested":
                centered = sampled - estimate
                row["p_value"] = (1 + np.count_nonzero(np.abs(centered) >= abs(estimate))) / (runs + 1)
        items.append(row)
    adjusted = holm_fixed([row["p_value"] for row in items], len(candidate_ids))
    for row, value in zip(items, adjusted):
        row["holm_p_value"] = float(value) if np.isfinite(value) else None
    return {"baseline": baseline, "family_size": len(candidate_ids), "rows": len(panel),
            "resamples": runs, "expected_block": block, "seed": seed, "contrasts": items,
            "interval_type": "individual percentile intervals, paired stationary block bootstrap"}


def tie_sensitivity(scores, count, *, repetitions=64, seed=42):
    """Measure membership sensitivity within ties without perturbing distinct scores."""
    scores = pd.Series(scores).dropna()
    if (not scores.index.is_unique or not 1 <= count <= len(scores)
            or not np.isfinite(scores).all() or repetitions < 1):
        raise ValueError("Invalid scores or requested cutoff")
    order = scores.sort_index().sort_values(ascending=False, kind="stable")
    boundary = order.iloc[count - 1]
    fixed, tied = list(order[order > boundary].index), list(order[order == boundary].index)
    seats = count - len(fixed)
    initial = set(tied[:seats])
    rng = np.random.default_rng(seed)
    changed = [seats - len(initial & {tied[i] for i in rng.choice(len(tied), seats, replace=False)})
               for _ in range(repetitions)]
    return {"boundary": float(boundary), "tied_assets": len(tied), "tied_seats": seats,
            "mean_turnover_at_cutoff": float(np.mean(changed) / count), "max_changed": max(changed),
            "seed": seed, "repetitions": repetitions, "unit": "membership, no fills simulated"}


def freeze_forward_signal(ledger, strategy_id, artifact, *, signal_at, trade_after, source_snapshot):
    """Record a prospective signal once. The ledger clock stamps receipt."""
    import datetime

    now = pd.Timestamp(datetime.datetime.now(datetime.timezone.utc))
    as_of, trade_after = aware_timestamp(signal_at), aware_timestamp(trade_after)
    if not as_of <= now < trade_after or not source_snapshot or not strategy_id:
        raise ValueError("Forward observations require current registration before the execution cutoff")
    artifact = Path(artifact).resolve()
    data = {"strategy_id": strategy_id, "signal_at": as_of.isoformat(), "trade_after": trade_after.isoformat(),
            "registered_at": utc_now(), "source_snapshot": source_snapshot, "prediction_sha256": digest(artifact)}
    key = identity([strategy_id, as_of.isoformat()])
    with closing(sqlite3.connect(ledger, timeout=30)) as connection, connection:
        connection.execute("""CREATE TABLE IF NOT EXISTS forward_signal (
            observation_id TEXT PRIMARY KEY, strategy_id TEXT NOT NULL, signal_at TEXT NOT NULL,
            trade_after TEXT NOT NULL, registered_at TEXT NOT NULL, source_snapshot TEXT NOT NULL,
            prediction_sha256 TEXT NOT NULL)""")
        connection.execute("""INSERT INTO forward_signal VALUES (?,?,?,?,?,?,?)""", (key, *data.values()))
    return {"id": key, **data}
