"""Frozen RD experimental protocol, matched portfolios and source seals."""
from pathlib import Path
import hashlib
import json
import re

import numpy as np
import pandas as pd

from experiment_tracker import identity
from research_review import source_path

SOURCE = Path(r"D:\Qlib研究续算_20261127")
PROVIDER = SOURCE / "round12_us_equity/sector_iterations/provider"
ENGINE = SOURCE / "cta_neutral_research/phase0.py"
MINE = SOURCE / "rdagent_alpha38/mine.py"
TEMPLATE = {
    "template": "sector_matched_five_session",
    "horizon": 5, "quantile": .2, "max_match_distance": .75,
    "controls": ["return15", "efficiency15", "volatility20", "dollar_volume20"],
    "positive_trend": True, "criterion": "paired_net_lower_95_above_zero",
}
CANDIDATE = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,39}")


def normalize_study(raw):
    from strategy_validation import bounded_int
    from datetime import date

    allowed = {"mode", "candidates", "protocol", "start", "end", "data_panel", "panel_features",
               "cash", "fee", "bootstrap_runs", "seed", "family_history_complete", "forward",
               "phase", "resume_from", "reuse_results"}
    if set(raw) - allowed:
        raise ValueError("Unknown RD study fields")
    phase = raw.get("phase", "explore")
    if phase not in ("explore", "validate"):
        raise ValueError("Phase must be explore or validate")
    protocol = raw.get("protocol", TEMPLATE)
    if protocol != TEMPLATE:
        raise ValueError("Unsupported experimental protocol. Use the declared sector-matched template.")
    candidates = raw.get("candidates")
    if not isinstance(candidates, list) or not 1 <= len(candidates) <= 12:
        raise ValueError("Declare 1 to 12 candidates, including failed candidates")
    names = set()
    cleaned = []
    for row in candidates:
        if (not isinstance(row, dict) or set(row) - {"id", "expr", "direction", "failed"}
                or not CANDIDATE.fullmatch(row.get("id", "")) or row["id"] in names):
            raise ValueError("Invalid or duplicate candidate")
        names.add(row["id"])
        expr = row.get("expr")
        failed = row.get("failed", False)
        if type(failed) is not bool or (not failed and (not isinstance(expr, str) or not 1 <= len(expr) <= 320)):
            raise ValueError("Each candidate needs an expression or an explicit failure")
        direction = row.get("direction", 1)
        if type(direction) is not int or direction not in (-1, 1):
            raise ValueError("Invalid direction")
        cleaned.append({"id": row["id"], "expr": expr, "direction": direction, "failed": failed})
    start, end = (date.fromisoformat(raw.get(key, default)).isoformat()
                  for key, default in (("start", "2017-01-03"), ("end", "2019-12-31")))
    if start >= end or start < "2017-01-03" or end > "2019-12-31":
        raise ValueError("Adaptive RD research is restricted to the exposed 2017-2019 development window")
    cash, fee = raw.get("cash", 100000), raw.get("fee", .0015)
    if (type(cash) not in (int, float) or not np.isfinite(cash) or not 1000 <= cash <= 1e8
            or type(fee) not in (int, float) or not np.isfinite(fee) or not 0 <= fee <= .02):
        raise ValueError("Invalid account settings")
    result = {"mode": "rd_study", "phase": phase, "candidates": cleaned, "protocol": protocol,
              "start": start, "end": end, "cash": cash, "fee": fee,
              "bootstrap_runs": bounded_int(raw.get("bootstrap_runs", 64 if phase == "explore" else 2000), "Bootstrap",
                                           32 if phase == "explore" else 2000, 10000),
              "seed": bounded_int(raw.get("seed", 42), "Seed", 0, 2**32 - 1)}
    reuse = raw.get("reuse_results", True)
    if type(reuse) is not bool:
        raise ValueError("reuse_results must be a Boolean")
    result["reuse_results"] = reuse
    if raw.get("resume_from") is not None:
        if not isinstance(raw["resume_from"],str) or not re.fullmatch(r"[a-f0-9]{12}",raw["resume_from"]):
            raise ValueError("resume_from must name an existing RD study job")
        result["resume_from"] = raw["resume_from"]
    # Cross-run historical completeness cannot be certified by a user-supplied boolean.
    if raw.get("family_history_complete"):
        raise ValueError("Legacy candidate completeness requires an independently reconstructed register")
    if "data_panel" in raw:
        path = source_path(raw["data_panel"])
        features = raw.get("panel_features", [])
        if not features or not all(CANDIDATE.fullmatch(name) for name in features):
            raise ValueError("Declare the supplied panel feature columns")
        result.update(data_panel=str(path), panel_features=features,
                      data_panel_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    if "forward" in raw:
        from research_review import normalize as normalize_review
        observed = normalize_review({"forward": raw["forward"]})["forward"]
        path = source_path(observed["outcomes"])
        observed["outcomes"] = str(path)
        result.update(forward=observed, forward_input_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    return result


def source_seal():
    files = [*PROVIDER.glob("calendars/*"), *PROVIDER.glob("instruments/*"),
             *PROVIDER.glob("features/*/*.day.bin"), ENGINE, MINE]
    return identity({str(path.relative_to(SOURCE)): hashlib.sha256(path.read_bytes()).hexdigest()
                     for path in sorted(files) if path.is_file()})


def load_features(request, cache_root):
    """Batch source expressions and share immutable, source-keyed feature artifacts."""
    import runpy
    import qlib
    from qlib.data import D

    validator = runpy.run_path(str(MINE))["check_expr"]
    formulas = [validator(row["expr"]) for row in request["candidates"] if not row["failed"]]
    common = ["$open", "$close", "$volume", "$close / Ref($close, 15) - 1",
              "($close-Ref($close,15))/(Sum(Abs($close-Ref($close,1)),15)+1e-12)",
              "Std($close/Ref($close,1)-1,20)", "Mean($close*$volume,20)"]
    initial_seal = source_seal()
    key = identity({"source": initial_seal, "formulas": formulas, "common": common})
    cache_root.mkdir(parents=True, exist_ok=True)
    path = cache_root / (key + ".parquet")
    groups = runpy.run_path(str(ENGINE))["load"](PROVIDER.parent)[0]
    symbols = sorted(s for group, names in groups.items() if group != "index" for s in names)
    from filelock import FileLock
    with FileLock(str(path) + ".lock", timeout=120):
        if path.is_file():
            frame = pd.read_parquet(path)
            reused = True
        else:
            qlib.init(provider_uri=str(PROVIDER), region="us", kernels=1,
                      expression_cache=None, dataset_cache=None)
            frame = D.features(symbols, common + formulas, freq="day")
            frame.columns = ["open", "close", "volume", *TEMPLATE["controls"],
                             *["score_" + str(i) for i in range(len(formulas))]]
            if source_seal() != initial_seal:
                raise ValueError("Source changed during feature evaluation")
            import uuid
            temporary = path.with_name(path.stem + "." + uuid.uuid4().hex + ".tmp")
            frame.to_parquet(temporary)
            temporary.replace(path)
            reused = False
    return frame, groups, {"source_sha256": initial_seal, "cache_key": key, "cache_reused": reused,
                           "cache_file": str(path), "formulas": formulas}


def matched_targets(frame, groups, score_column, direction, protocol):
    controls = protocol["controls"]
    sector = {s: key for key, names in groups.items() if key != "index" for s in names}
    instruments = sorted(sector)
    data = frame.reset_index()
    data["sector"] = data.instrument.map(sector)
    dates = pd.DatetimeIndex(sorted(data.datetime.unique()))
    upper = pd.DataFrame(0., index=dates, columns=instruments)
    lower = upper.copy()
    pairs, coverage = [], []
    for stamp, cross in data.groupby("datetime", sort=True):
        valid = cross.dropna(subset=[score_column, "close", "volume", *controls]).copy()
        valid = valid[(valid.close > 0) & (valid.volume > 0) & (valid.return15 > 0)]
        valid["score"] = valid[score_column] * direction
        ranks = valid[controls].rank(pct=True)
        chosen = []
        for industry, group in valid.groupby("sector", sort=True):
            group = group.sort_values(["score", "instrument"], kind="stable")
            count = max(1, int(len(group) * protocol["quantile"]))
            if len(group) < 2 * count:
                continue
            low, high = group.iloc[:count], group.iloc[-count:]
            available = set(low.index)
            for top in high.index:
                distances = [(float(np.linalg.norm(ranks.loc[top] - ranks.loc[bottom])),
                              str(valid.loc[bottom, "instrument"]), bottom) for bottom in available
                             if valid.loc[top, "score"] > valid.loc[bottom, "score"]]
                if not distances:
                    continue
                distance, _, bottom = min(distances)
                if distance <= protocol["max_match_distance"]:
                    available.remove(bottom)
                    top_symbol, bottom_symbol = valid.loc[top, "instrument"], valid.loc[bottom, "instrument"]
                    chosen.append((top_symbol, bottom_symbol))
                    pairs.append({"date": stamp, "sector": industry, "upper": top_symbol,
                                  "lower": bottom_symbol, "distance": distance})
        budget = min(.75, len(chosen) * .08)
        for top, bottom in chosen:
            upper.loc[stamp, top] = budget / len(chosen)
            lower.loc[stamp, bottom] = budget / len(chosen)
        coverage.append({"date": stamp, "eligible": len(valid), "matched_pairs": len(chosen), "budget": budget})
    return upper, lower, pd.DataFrame(pairs), pd.DataFrame(coverage)

