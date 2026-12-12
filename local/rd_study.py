"""Unified RD research task. Every scientific conclusion carries its evidence scope."""
from pathlib import Path
import json

import numpy as np
import pandas as pd

from experiment_tracker import ExperimentTracker, digest, identity, utc_now
from rd_experiment import PROVIDER, TEMPLATE, load_features, matched_targets, source_seal
from rd_native_account import run_account
from research_protocol import paired_stationary, tie_sensitivity
from storage import atomic_json


def account_pair(upper, lower, request, destination, **scenario):
    settings = {key: request[key] for key in ("start", "end", "cash", "fee")}
    settings.update(gross=.75, horizon=scenario.pop("horizon", 5), source_sha256=source_seal())
    settings["cash"] *= scenario.pop("capital_multiple", 1)
    tracker = ExperimentTracker()
    parent = next((path.name for path in destination.parents if path.parent.name == "jobs"), None)
    def run_leg(targets, leg):
        with tracker.attempt("rd_native_account", {"settings":settings, "leg":leg, **scenario},
                             parent=parent) as attempt:
            resume = None
            if request.get("resume_from"):
                jobs = Path(__file__).parent / "jobs"
                relative = destination.relative_to(jobs / parent)
                resume = jobs / request["resume_from"] / relative / leg
            values, summary = run_account(targets, PROVIDER, settings, destination / leg, resume=resume, **scenario)
            for artifact in ("report.csv", "positions.pkl", "orders_and_fills.json", "requested_orders.json",
                             "statements.json", "targets.csv", "summary.json"):
                tracker.artifact(attempt, "rd_native_account", artifact, Path(summary["artifact_directory"])/artifact)
        return values, summary
    top, top_summary = run_leg(upper, "upper")
    bottom, bottom_summary = run_leg(lower, "lower")
    if not top.index.equals(bottom.index):
        raise ValueError("Candidate and control calendars diverged")
    return pd.DataFrame({"control": bottom, "candidate": top}), {
        "upper": top_summary, "lower": bottom_summary}


def pair_test(panel, request):
    return paired_stationary(panel, baseline="control", candidate_ids=["candidate"],
                             runs=request["bootstrap_runs"], block=min(10, len(panel)), seed=request["seed"])


def infer(test):
    row = test["contrasts"][0]
    if row["status"] != "tested":
        return "insufficient"
    if row["interval"][0] > 0 and row["holm_p_value"] < .05:
        return "supported_in_development"
    if row["interval"][1] < 0 and row["holm_p_value"] < .05:
        return "negative_in_development"
    return "inconclusive_in_development"


def freeze_protocol(request, output, source, tracker):
    protocol_request = {key:value for key,value in request.items() if key not in ("forward","forward_input_sha256","resume_from","reuse_results")}
    implementation = {name: digest(Path(__file__).parent/name) for name in (
        "rd_experiment.py", "rd_native_account.py", "rd_study.py", "rd_records.py", "research_methods.py",
        "research_protocol.py", "strategy_validation.py")}
    snapshot = output / "implementation"
    snapshot.mkdir(exist_ok=True)
    for name, checksum in implementation.items():
        content = (Path(__file__).parent/name).read_bytes()
        import hashlib
        if hashlib.sha256(content).hexdigest() != checksum:
            raise ValueError("Research implementation changed while freezing")
        (snapshot/name).write_bytes(content)
    protocol_id = identity({"request": protocol_request, "source": source, "implementation": implementation})
    with tracker.connect() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS rd_frozen_protocol(
            protocol_id TEXT PRIMARY KEY, registered_at TEXT NOT NULL,
            request_json TEXT NOT NULL, source_sha256 TEXT NOT NULL)""")
        db.execute("INSERT OR IGNORE INTO rd_frozen_protocol VALUES(?,?,?,?)",
                   (protocol_id, utc_now(), json.dumps(request, sort_keys=True), source))
        registered = db.execute("SELECT registered_at FROM rd_frozen_protocol WHERE protocol_id=?",
                                (protocol_id,)).fetchone()[0]
    result = {"protocol_id": protocol_id, "registered_at": registered,
              "source_sha256": source, "implementation_sha256": implementation,
              "candidate_family": request["candidates"],
              "history_complete": False, "scope": "declared family only",
              "forward_state": "awaiting_fresh_signal_and_independent_outcomes"}
    atomic_json(output / "frozen_protocol.json", result)
    return result


def _execute_study(request, output):
    from research_methods import factor_diagnostics, causal_model_check, market_regimes, risk_proposal
    from research_review import audit_panel
    from strategy_validation import engine, selection_diagnostics

    output = Path(output)
    tracker = ExperimentTracker()
    report = {"mode": "rd_study", "engine": "qlib_native_account_and_Daru",
              "admission_state": "blocked", "independent": False,
              "stages": {}, "candidates": {}, "feedback_window": "development"}
    stages = report["stages"]

    def stage(name, callback):
        tracker.record(output.name, "rd_study", "stage_started", name=name)
        try:
            value = callback()
        except Exception as error:
            value = {"status": "failed", "error_type": type(error).__name__, "reason": str(error)[:1000]}
        stages[name] = value
        atomic_json(output / "progress.json", report)
        tracker.record(output.name, "rd_study", "stage_finished", name=name, evidence=value)
        return value

    frozen = stage("protocol", lambda: {"status": "completed", **freeze_protocol(
        request, output, source_seal(), tracker)})

    def data_admission():
        if "data_panel" not in request:
            return {"status": "blocked", "reason": "Missing independently sourced PIT panel",
                    "missing": ["historical_membership", "adjustments", "corporate_actions",
                                "feature_available_at", "label_available_at"],
                    "scope": "diagnostic research on exposed historical data"}
        path = Path(request["data_panel"])
        if digest(path) != request["data_panel_sha256"]:
            raise ValueError("Data admission packet changed")
        data = pd.read_parquet(path) if path.suffix == ".parquet" else pd.read_csv(path)
        result, _ = audit_panel(data, {"features": request["panel_features"], "as_of": utc_now()})
        # The table's declared clocks are checked, while vendor publication certification stays separate.
        return result
    admission = stage("data_admission", data_admission)
    if request["phase"] == "validate" and (admission.get("status") != "verified"
                                          or not admission.get("vendor_publication_certified", False)):
        stages["validation_gate"] = {"status": "blocked", "reason": "Strict validation requires certified PIT source evidence"}
        return report
    if all(row["failed"] for row in request["candidates"]):
        report["candidates"] = {row["id"]:{"status":"declared_failed"} for row in request["candidates"]}
        stages["statistical_family"] = {"status":"blocked","reason":"All declared candidates failed"}
        return report
    try:
        frame, groups, provenance = load_features(request, output.parent.parent / "research/rd_feature_cache")
    except Exception as error:
        stages["features"] = {"status": "failed", "reason": str(error)[:1000]}
        return report
    stages["features"] = {"status": "completed", **provenance}
    if provenance["source_sha256"] != frozen.get("source_sha256"):
        raise ValueError("Study source differs from the frozen protocol")
    tracker.artifact(output.name, "rd_study", "features", provenance["cache_file"])
    score_index = 0
    family = []
    for candidate in request["candidates"]:
        name = candidate["id"]
        family.append(name)
        if candidate["failed"]:
            report["candidates"][name] = {"status": "declared_failed"}
            continue
        column = "score_" + str(score_index)
        score_index += 1
        try:
            upper, lower, pairs, coverage = matched_targets(
                frame, groups, column, candidate["direction"], request["protocol"])
            folder = output / name
            folder.mkdir(exist_ok=True)
            upper.to_csv(folder / "upper_targets.csv")
            lower.to_csv(folder / "lower_targets.csv")
            pairs.to_csv(folder / "matched_pairs.csv", index=False)
            coverage.to_csv(folder / "match_coverage.csv", index=False)
            target_key = identity({"upper": digest(folder / "upper_targets.csv"),
                                   "lower": digest(folder / "lower_targets.csv")})
            tracker.record(output.name, "rd_study", "candidate_registered", candidate=name,
                           target_sha256=target_key, expr=candidate["expr"])
            native, summary = account_pair(upper, lower, request, folder / "base")
            native.to_csv(folder / "net_returns.csv")
            # Compare executed outcomes, rather than file formatting, when detecting effective duplicates.
            canonical = native.round(12).to_csv(float_format="%.12f")
            outcome_key = identity({"dates_and_returns": canonical})
            for other in report["candidates"].values():
                if other.get("outcome_sha256") == outcome_key:
                    tracker.record(output.name, "rd_study", "duplicate_outcome", candidate=name)
            test = pair_test(native, request)
            result = {"status": "completed", "native_account": summary, "target_sha256": target_key,
                      "outcome_sha256": outcome_key, "paired_stationary": test,
                      "hypothesis_test": infer(test), "independent": False,
                      "mean_daily_increment_bps": float((native.candidate-native.control).mean()*10000),
                      "control": "sector-matched bottom-score portfolio"}
            report["candidates"][name] = result

            def robustness():
                outcomes = {}
                for label, options in {
                    "fee_x2": {"fee_multiple": 2},
                    "delay_1": {"delay": 1},
                    "slippage_10bps": {"slippage_bps": 10},
                    "capital_x10": {"capital_multiple": 10, "participation": .01},
                    "participation_1pct": {"participation": .01},
                    "partial_fill_extreme": {"participation": .000001},
                    "horizon_4": {"horizon": 4},
                    "horizon_6": {"horizon": 6},
                    "baseline_replay": {},
                }.items():
                    if request["phase"] == "explore" and label not in ("fee_x2","baseline_replay"):
                        continue
                    with tracker.attempt("rd_native_scenario", {"candidate": name, **options},
                                         parent=output.name) as scenario_id:
                        panel, metrics = account_pair(upper, lower, request, folder / label, **options)
                        panel.to_csv(folder / label / "net_returns.csv")
                        tracker.artifact(scenario_id, "rd_native_scenario", "net_returns",
                                         folder / label / "net_returns.csv")
                    outcomes[label] = {"paired_stationary": pair_test(panel, request),
                                       "accounts": metrics}
                    if label == "baseline_replay":
                        error = float(np.abs(panel.to_numpy()-native.to_numpy()).max())
                        if not panel.index.equals(native.index) or error > 1e-10:
                            raise ValueError("Native baseline failed daily reconciliation")
                        outcomes[label]["max_daily_error"] = error
                regimes = market_regimes(pd.DataFrame({"return":native.candidate, "cost":0.,
                                                       "bench":native.control}))
                return {"status": "completed", "scenarios": outcomes, "market_regimes": regimes,
                        "slippage_scope": "adverse 10bp order-price stress; order-book calibration requires intraday quotes"}
            stage(name + "_robustness", robustness)
            tracker.artifact(output.name, "rd_study", "native_returns", folder / "net_returns.csv")
        except Exception as error:
            report["candidates"][name] = {"status": "failed", "error_type": type(error).__name__,
                                           "reason": str(error)[:1000]}
            tracker.record(output.name, "rd_study", "candidate_failed", candidate=name,
                           reason=str(error)[:1000])
    def statistical_family():
        complete = [name for name in family if report["candidates"][name].get("status") == "completed"]
        if not complete:
            return {"status": "blocked", "reason": "No eligible native candidate ledgers", "family": family}
        deltas = pd.DataFrame({name: pd.read_csv(output/name/"net_returns.csv", index_col=0,
                                               parse_dates=True).eval("candidate-control") for name in complete})
        # Full declared family includes failed candidates as unavailable alternatives.
        deltas.insert(0, "zero_increment", 0.)
        family_test = paired_stationary(deltas, baseline="zero_increment", candidate_ids=family,
                                        runs=request["bootstrap_runs"], block=10, seed=request["seed"])
        for contrast in family_test["contrasts"]:
            name = contrast["candidate"]
            if name in complete:
                report["candidates"][name]["hypothesis_test"] = infer({"contrasts":[contrast]})
                report["candidates"][name]["family_holm_p_value"] = contrast["holm_p_value"]
        unique = {}
        aliases = {}
        for name in complete:
            outcome = report["candidates"][name]["outcome_sha256"]
            if outcome in unique:
                aliases[name] = unique[outcome]
            else:
                unique[outcome] = name
        statistics = {"status": "blocked", "reason": "Need a complete family and at least two distinct account outcomes"}
        if len(complete) == len(family) and len(unique) >= 2:
            engine()
            from backtester import dsr, multitest
            values = deltas[list(unique.values())]
            trial_sharpes = [dsr.sharpe_per_observation(values[name]) for name in values]
            statistics = selection_diagnostics(values.iloc[:,0], trial_sharpes,
                                                (1+values).cumprod().to_numpy(),
                                                folds=4 if request["phase"] == "explore" else 16)
            reality = multitest.white_reality_check(values.to_numpy(), n_resamples=request["bootstrap_runs"],
                                                   mean_block=10, seed=request["seed"])
            statistics["white_reality_check"] = {key: value for key,value in reality.items() if key != "V_dist"}
        return {"status": "partial", "family": family, "paired_family": family_test,
                "declared_family_statistics": statistics, "outcome_aliases": aliases,
                "distinct_completed_outcomes": len(unique),
                "historical_selection_bias": "blocked_missing_legacy_candidate_universe",
                "scope": "declared family multiplicity only"}
    stage("statistical_family", statistical_family)

    def factor_model():
        # These clocks describe derived historical labels only. They do not certify publication history.
        close = frame["close"].unstack("instrument")
        opening = frame["open"].unstack("instrument")
        label = opening.shift(-6).div(opening.shift(-1)).sub(1)
        fields = [name for name in frame if name.startswith("score_")]
        sample = frame.reset_index().rename(columns={"datetime": "decision_at"})
        sample["decision_at"] = pd.to_datetime(sample.decision_at)
        sample["label"] = [label.loc[date, symbol] for date, symbol in
                           zip(sample.decision_at, sample.instrument)]
        calendar = close.index
        mature = pd.Series(calendar, index=calendar).shift(-6)
        sample["label_available_at"] = sample.decision_at.map(mature)
        sample = sample[(sample.decision_at >= request["start"]) & (sample.decision_at <= request["end"])]
        sample.loc[sample.label_available_at > pd.Timestamp(request["end"]), "label"] = np.nan
        sample = sample.dropna(subset=fields).reset_index(drop=True)
        options = {"features": fields, "baseline_feature": fields[0], "failed_candidates": [],
                   "development_end": pd.Timestamp(request["start"]) + pd.Timedelta(days=180),
                   "bootstrap_runs": request["bootstrap_runs"], "block":10, "seed":request["seed"],
                   "train_dates":60}
        if len(fields) == 1:
            # Add the fixed price-efficiency control for incremental diagnostics.
            sample["price_control"] = sample["efficiency15"]
            sample = sample.dropna(subset=["price_control"]).reset_index(drop=True)
            fields.append("price_control")
            options["baseline_feature"] = "price_control"
        factor, daily = factor_diagnostics(sample, options)
        model, predictions = causal_model_check(sample, options)
        daily.to_csv(output/"factor_rank_ic.csv")
        predictions.to_csv(output/"rolling_model.csv", index=False)
        last = sample.groupby("decision_at").tail(len(close.columns))
        scores = last.groupby("decision_at").get_group(last.decision_at.max()).set_index("instrument")[fields[0]]
        ties = tie_sensitivity(scores, max(1,len(scores)//5))
        return {"status": "completed", "factor": factor, "model": model, "tie_sensitivity": ties,
                "model_contract": {"features": fields, "label_horizon_sessions": 5,
                                   "preprocessing_fit": "mature training rows only",
                                   "selection": "fixed ridge penalty 0.1; no evaluation-period tuning",
                                   "ensemble": "fixed equal rank blend", "lifecycle": "research_only"},
                "clock_scope": "derived development observations; vendor availability remains unverified"}
    stage("factor_and_model", factor_model)

    def risk():
        from rd_experiment import PROVIDER
        close = frame.close.unstack("instrument")
        past = close.pct_change(fill_method=None).loc[close.index < pd.Timestamp(request["start"])].tail(100).dropna(axis=1)
        if len(past.columns) < 3:
            return {"status":"blocked", "reason":"Insufficient complete risk history"}
        market_proxy = past.mean(axis=1)
        beta = past.apply(lambda series: series.cov(market_proxy) / market_proxy.var())
        meta = pd.DataFrame({"instrument": past.columns, "industry":
            [{s:k for k,v in groups.items() for s in v}.get(s,"unknown") for s in past.columns],
            "beta": beta.to_numpy(), "available_at": pd.Timestamp(request["start"], tz="UTC")})
        past.index = past.index.tz_localize("UTC")
        result, weights = risk_proposal(past, meta, {
            "as_of":pd.Timestamp(request["start"], tz="UTC"), "max_weight":.08,
            "industry_cap":.25, "min_beta":0., "max_beta":2.,
            "pca_components":2, "shrinkage":.15})
        weights.to_csv(output/"risk_weights.csv", index=False)
        return {"status": "completed", "proposals":result, "applied_to_matched_experiment":False,
                "metadata_scope":"static groups and past-only equal-weight-market proxy betas; allocation diagnostics only"}
    stage("risk_models", risk)

    def forward():
        if "forward" not in request:
            return {"status": "waiting", "protocol_id": frozen.get("protocol_id"),
                    "reason": "Protocol frozen now; fresh source signals and independent outcomes are pending",
                    "register_command": "research_cli freeze-forward; use protocol_id as source snapshot"}
        from research_review import forward_evaluate
        observation = request["forward"]
        if observation["source_snapshot"] != frozen["protocol_id"]:
            raise ValueError("Forward observation does not belong to this frozen protocol")
        path = Path(observation["outcomes"])
        if digest(path) != request["forward_input_sha256"]:
            raise ValueError("Forward outcome changed after submission")
        def load_outcomes(handle):
            return pd.read_parquet(handle) if Path(handle).suffix == ".parquet" else pd.read_csv(handle)
        return {"status": "completed", **forward_evaluate(observation, pd.Timestamp.now(tz="UTC"),
                                                         load_outcomes, tracker, output.name)}
    stage("forward", forward)
    stages["unified_review"] = {"status": "blocked",
        "reasons": ["PIT source certification is incomplete",
                    "Exposed development history cannot certify independent evidence",
                    "Historical candidate completeness is unverified",
                    "Fresh forward evidence is pending"]}
    report["feedback"] = {
        "status": "native_development_study", "research_admission": "blocked", "independent": False,
        "hypothesis_tests": {name: {"status": value.get("hypothesis_test",value["status"]),
                                  "mean_daily_increment_bps": value.get("mean_daily_increment_bps"),
                                  "paired_stationary": value.get("paired_stationary")}
                             for name, value in report["candidates"].items()},
        "blocked_stages": {name: value for name,value in stages.items()
                           if value.get("status") in ("blocked","failed","waiting")},
    }
    if source_seal() != frozen.get("source_sha256"):
        raise ValueError("Study source changed during native experiments")
    atomic_json(output / "progress.json", report)
    tracker.record(output.name, "rd_study", "admission", state="blocked", feedback=report["feedback"])
    return report


def execute_study(request, output):
    from rd_records import StudyHistory, finalize_study, request_key

    output = Path(output)
    source = source_seal()
    key = request_key(request, source)
    history = StudyHistory()
    if request.get("resume_from"):
        previous = Path(__file__).parent / "jobs" / request["resume_from"]
        old_identity = json.loads((previous/"study_identity.json").read_text(encoding="utf-8"))
        if old_identity["study_key"] != key:
            raise ValueError("Resume requires identical protocol, data, phase and implementation")
    atomic_json(output/"study_identity.json", {"study_key":key, "source_sha256":source, "phase":request["phase"]})
    if request.get("reuse_results", True):
        cached = history.lookup(key)
        if cached is not None:
            job, result = cached
            result = json.loads(json.dumps(result))
            result["reused_from"] = job
            result["reference_artifacts"] = {
                "directory": str(Path(__file__).parent/"jobs"/job),
                "manifest": result.pop("artifact_manifest", {})}
            ExperimentTracker().record(output.name, "rd_study", "historical_result_reused", source_job=job,
                                       independent_observations_added=0)
            return finalize_study(request, output, result, key)
    try:
        result = _execute_study(request, output)
    except Exception as error:
        progress = output/"progress.json"
        result = json.loads(progress.read_text(encoding="utf-8")) if progress.is_file() else {
            "mode":"rd_study", "admission_state":"blocked", "candidates":{}, "stages":{}}
        result["stages"]["execution"] = {"status":"failed", "reason":str(error)[:1000]}
    return finalize_study(request, output, result, key)

