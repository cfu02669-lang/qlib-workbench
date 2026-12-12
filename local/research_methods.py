"""Bounded offline methods used by the workbench research review."""
from itertools import combinations

import numpy as np
import pandas as pd

from research_protocol import paired_stationary

MIN_ASSETS = 5


def candidate_names(features):
    return [f"rank/{name}" for name in features] + [f"spread/{left}/{right}" for left, right in combinations(features, 2)]


def rank_features(frame, features):
    return frame.groupby("decision_at", sort=False)[features].rank(pct=True) - 0.5


def _corr(left, right):
    pair = pd.concat([left, right], axis=1).dropna()
    if len(pair) < MIN_ASSETS or (pair.nunique() < 2).any():
        return np.nan
    return float(pair.iloc[:, 0].rank().corr(pair.iloc[:, 1].rank()))


def development_clusters(features, daily_correlations):
    from scipy.cluster.hierarchy import fcluster, linkage
    from scipy.spatial.distance import squareform

    threshold, minimum_dates = .9, 10
    distances = np.ones((len(features), len(features))) - np.eye(len(features))
    positions = {name: index for index, name in enumerate(features)}
    pairs = []
    for (left, right), observations in daily_correlations.items():
        valid = [abs(value) for value in observations if np.isfinite(value)]
        mean_abs = float(np.mean(valid)) if valid else None
        pairs.append({'features':[left,right], 'usable_dates':len(valid), 'mean_abs_rank_correlation':mean_abs})
        if len(valid) >= minimum_dates:
            i, j = positions[left], positions[right]
            distances[i,j] = distances[j,i] = 1 - min(mean_abs,1)
    groups = {}
    labels = (fcluster(linkage(squareform(distances),method='complete'),1-threshold+1e-12,criterion='distance')
              if len(features)>1 else (1,))
    for label, feature in zip(labels,features):
        groups.setdefault(int(label),[]).append(feature)
    return {'method':'complete linkage, mean absolute daily Spearman', 'threshold':threshold,
            'min_common_dates':minimum_dates,'groups':list(groups.values()),'pair_evidence':pairs}


def _period_stability(holdout, baseline, family):
    results = []
    for positions in np.array_split(np.arange(len(holdout)),3):
        if not len(positions):
            continue
        period = holdout.iloc[positions]
        rows = []
        for name in family:
            delta = (period[name] - period[baseline]).dropna() if name in period else pd.Series(dtype=float)
            rows.append({'candidate':name,'paired_dates':len(delta),
                         'mean_ic_improvement':float(delta.mean()) if len(delta) else None})
        results.append({'start':period.index[0],'end':period.index[-1],'effects':rows})
    return results


def factor_diagnostics(frame, options, ranked=None):
    features = options['features']
    ranked = rank_features(frame, features) if ranked is None else ranked
    catalog = {f"rank/{name}": ranked[name] for name in features}
    catalog.update({f"spread/{left}/{right}": ranked[left] - ranked[right]
                    for left, right in combinations(features, 2)})
    base = options["baseline_feature"]
    baseline_name = f"rank/{base}"
    family = [name for name in candidate_names(features) if name != baseline_name] + options["failed_candidates"]
    cutoff = pd.Timestamp(options["development_end"])
    redundant = {name: [] for name in family if name in catalog}
    daily_correlations = {pair:[] for pair in combinations(features,2)}
    scores = []
    complete_dates = []
    for stamp, group in frame.groupby("decision_at", sort=True):
        idx = group.index
        benchmark = ranked.loc[idx, base]
        observable = group.label.notna().all()
        if observable:
            complete_dates.append(stamp)
        row = {"decision": stamp, baseline_name: _corr(benchmark, group.label) if observable else np.nan}
        if stamp <= cutoff:
            for (left,right), values in daily_correlations.items():
                values.append(_corr(ranked.loc[idx,left],ranked.loc[idx,right]))
        for name in redundant:
            candidate = catalog[name].loc[idx]
            if stamp <= cutoff:
                redundant[name].append(_corr(benchmark, candidate))
            if not observable or benchmark.nunique() < 2:
                row[name] = np.nan
                continue
            # Orthogonalize using only contemporaneous cross-sectional features.
            # The label is used only to measure the resulting ranking score.
            matrix = np.column_stack((np.ones(len(idx)), benchmark))
            residual = candidate - matrix @ np.linalg.lstsq(matrix, candidate, rcond=None)[0]
            scale = float(residual.std(ddof=0))
            combined = benchmark + residual * (benchmark.std(ddof=0) / scale) if scale > 1e-10 else None
            row[name] = _corr(combined, group.label) if combined is not None else np.nan
        scores.append(row)
    daily = pd.DataFrame(scores).set_index("decision")
    redundancy = []
    for name in family:
        values = [abs(x) for x in redundant.get(name, ()) if np.isfinite(x)]
        redundancy.append({"candidate": name, "usable_dates": len(values),
                           "mean_abs_rank_correlation_to_baseline": float(np.mean(values)) if values else None,
                           "flag_at_0_9": bool(values and np.mean(values) >= .9)})
    # Paired ranks must use the same decision grid, even if removing a failed
    # candidate would make the multiple-testing report look better.
    after_cutoff = daily.index > cutoff
    holdout = daily.loc[after_cutoff & daily.index.isin(complete_dates)]
    test = {"status": "unavailable", "family_size": len(family)}
    if family and len(holdout) >= 30 and holdout[baseline_name].notna().all():
        test = paired_stationary(holdout, baseline=baseline_name, candidate_ids=family,
                                 runs=options["bootstrap_runs"], block=min(options["block"], len(holdout)),
                                 seed=options["seed"])
    return {"baseline": baseline_name, "candidate_family": family, "development_redundancy": redundancy,
            "development_clusters": development_clusters(features,daily_correlations),
            "out_of_development_rank_ic": test,
            "incomplete_label_dates_excluded": int(after_cutoff.sum()-len(holdout)),
            "subperiod_stability": _period_stability(daily.loc[after_cutoff],baseline_name,family),
            "effect_definition": "RankIC of baseline plus scale-matched candidate residual minus baseline RankIC on the same dates",
            "independent_evidence": False}, daily


def causal_model_check(frame, options, ranked=None):
    ranked = rank_features(frame, options['features']) if ranked is None else ranked
    matrix = ranked.to_numpy(dtype=float)
    labels = frame.label.to_numpy(dtype=float)
    available = frame.label_available_at
    decision = frame.decision_at
    daily = []
    cutoff = pd.Timestamp(options["development_end"])
    for stamp, group in frame.groupby("decision_at", sort=True):
        if stamp <= cutoff or group.label.isna().any():
            continue
        admissible = (decision < stamp) & (available < stamp)
        prior = decision.loc[admissible].drop_duplicates().iloc[-options["train_dates"]:]
        if len(prior) < 10:
            continue
        train_mask = admissible & decision.isin(prior)
        x_train, y_train = matrix[train_mask], labels[train_mask]
        center = x_train.mean(axis=0)
        x_train = x_train - center
        ridge = np.linalg.solve(x_train.T @ x_train + .1 * np.eye(x_train.shape[1]),
                                x_train.T @ (y_train - y_train.mean()))
        x = matrix[group.index]
        ridge_score = pd.Series((x - center) @ ridge, index=group.index)
        blend_score = pd.Series(x.mean(axis=1), index=group.index)
        daily.append({"decision": stamp, "training_rows": int(train_mask.sum()),
                      "last_training_label_available_at": available.loc[train_mask].max(),
                      "ridge_rank_ic": _corr(ridge_score, group.label),
                      "equal_rank_blend_ic": _corr(blend_score, group.label)})
    values = pd.DataFrame(daily)
    means = {column: values[column].mean() for column in ("ridge_rank_ic","equal_rank_blend_ic")} if daily else {}
    return {"evaluation_dates": len(daily), "mean_rank_ic": means,
            "protocol": "past-only training; mature labels before each decision, evaluation on complete realized cross-sections"}, values


def risk_proposal(returns, metadata, options):
    import cvxpy as cp
    from qlib.model.riskmodel import ShrinkCovEstimator, StructuredCovEstimator

    as_of = pd.Timestamp(options["as_of"])
    past = returns.loc[returns.index < as_of]
    universe = list(past.columns)
    if len(past) < max(30,len(universe)+2) or not np.isfinite(past).all().all():
        raise ValueError("Risk estimation requires complete aligned pre-cutoff returns")
    if metadata.instrument.duplicated().any() or set(metadata.instrument) != set(universe):
        raise ValueError("Industry and Beta metadata must cover the exact risk universe")
    metadata = metadata.set_index("instrument").loc[universe]
    if ((metadata.available_at > as_of).any() or metadata.industry.isna().any()
            or not np.isfinite(metadata.beta).all()):
        raise ValueError("Risk constraints include unavailable or invalid industry or Beta information")
    pca_components = min(options["pca_components"],len(universe)-1)
    models = {"shrinkage":ShrinkCovEstimator(alpha=options["shrinkage"],scale_return=False),
              "pca":StructuredCovEstimator(num_factors=pca_components,scale_return=False)}
    outputs, proposed = {}, []
    for name, model in models.items():
        covariance = np.asarray(model.predict(past, is_price=False),dtype=float)
        covariance = (covariance + covariance.T) / 2
        ridge = max(1e-10,-float(np.linalg.eigvalsh(covariance).min())+1e-10)
        covariance += ridge * np.eye(len(universe))
        weights = cp.Variable(len(universe), nonneg=True)
        beta = metadata.beta.to_numpy()
        industries = {label: (metadata.industry == label).to_numpy() for label in sorted(set(metadata.industry))}
        constraints = [cp.sum(weights) == 1, weights <= options["max_weight"],
                       beta @ weights >= options["min_beta"], beta @ weights <= options["max_beta"]]
        constraints.extend(cp.sum(weights[mask]) <= options["industry_cap"] for mask in industries.values())
        problem = cp.Problem(cp.Minimize(cp.quad_form(weights, cp.psd_wrap(covariance))), constraints)
        problem.solve()
        row = {"status": problem.status, "historical_days": len(past)}
        if weights.value is not None:
            solved = np.asarray(weights.value)
            exposure = {label:float(solved[mask].sum()) for label, mask in industries.items()}
            portfolio_beta = float(beta @ solved)
            tolerance = 1e-5
            admissible = (abs(solved.sum()-1) <= tolerance and solved.min() >= -tolerance
                          and solved.max() <= options["max_weight"] + tolerance
                          and max(exposure.values()) <= options["industry_cap"] + tolerance
                          and options["min_beta"]-tolerance <= portfolio_beta <= options["max_beta"]+tolerance)
            if admissible:
                row.update(beta=portfolio_beta, industry_exposure=exposure,
                           estimated_daily_volatility=float(np.sqrt(max(problem.value,0))))
                proposed.extend({"method":name,"instrument":asset,"weight":float(weight)}
                                for asset, weight in zip(universe, solved))
            else:
                row["status"] = "constraint_check_failed"
        outputs[name] = row
    return outputs, pd.DataFrame(proposed, columns=["method","instrument","weight"])


def market_regimes(account):
    lagged = account["bench"].shift(1).rolling(20,min_periods=20).mean()
    regime = pd.Series(np.where(lagged>0.001,"up",np.where(lagged < -0.001,"down","neutral")),
                       index=account.index).where(lagged.notna()).rename("regime")
    returns = (account["return"] - account["cost"]).rename("net")
    by_regime = pd.concat([regime,returns],axis=1).dropna().groupby("regime").net
    return {"clock":"previous 20 realized benchmark bars", "missing_days":int(regime.isna().sum()),
            "states":{name: {"days":len(group),"mean_net_return":float(group.mean())}
                      for name, group in by_regime}}


def simulated_paths(returns, options):
    """Scenario distribution under an explicit jump assumption and fitted diffusion."""
    r = np.asarray(returns,dtype=float)
    if len(r) < 30 or not np.isfinite(r).all() or (r<=-1).any():
        return {"status":"unavailable","required_days":30}
    fitted = np.log1p(r)
    rng = np.random.default_rng(options["seed"])
    rows, cols = options["simulations"], options["simulation_days"]
    gaussian = rng.normal(fitted.mean(),fitted.std(ddof=1),size=(rows,cols))
    counts = rng.poisson(options["jump_intensity"],size=(rows,cols))
    shocks = counts * options["jump_mean"] + np.sqrt(counts) * rng.normal(0,options["jump_sigma"],size=(rows,cols))
    return {"paths":rows,"days":cols,"assumptions":{
        "fitted_daily_log_mean":float(fitted.mean()),"fitted_daily_log_sigma":float(fitted.std(ddof=1)),
        "jump_intensity":options["jump_intensity"],"jump_log_mean":options["jump_mean"],"jump_log_sigma":options["jump_sigma"]},
        "gbm_total_return_quantiles":np.expm1(np.quantile(gaussian.sum(axis=1),[.05,.5,.95])).tolist(),
        "jump_diffusion_total_return_quantiles":np.expm1(np.quantile((gaussian+shocks).sum(axis=1),[.05,.5,.95])).tolist(),
        "quantiles":[.05,.5,.95],"status":"scenario"}
