"""Review an offline research packet with explicit data and evidence contracts."""
from datetime import datetime, timezone
import math
from pathlib import Path
import re

import numpy as np
import pandas as pd

from experiment_tracker import DEFAULT_LEDGER, ExperimentTracker, digest
from job_config import ROOT, resolve_run
from research_protocol import aware_timestamp
from storage import read_object

NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,39}")
RUN_ID = re.compile(r"(?:local:dual_ma_\d{8}_\d{6}_\d{6}|mlflow:[A-Za-z0-9]{4,64})")
TIMES = ("effective_at","available_at","decision_at","label_end","label_available_at",
         "member_effective_from","member_effective_to","member_available_at","adjustment_available_at",
         "corporate_action_available_at")
TEXT = ("instrument","price_basis","corporate_action_status","source_vintage")
RESERVED = set(TIMES + TEXT + ("member","label"))
MAX_INPUT_BYTES = 64 * 1024**2


def source_path(raw):
    if not isinstance(raw,str) or not raw.strip():
        raise ValueError("Specify a local CSV or Parquet file")
    base = ROOT.parent
    path = Path(raw)
    path = (path if path.is_absolute() else base/path).resolve()
    if (not path.is_relative_to(base) or not path.is_file()
            or path.suffix.lower() not in {".csv",".parquet"} or path.stat().st_size > MAX_INPUT_BYTES
            or {part.lower() for part in path.relative_to(base).parts} & {"private",".git",".venv"}):
        raise ValueError("Research inputs must be local project CSV or Parquet files up to 64 MiB")
    return path


def _number(value,key,low,high):
    if type(value) not in (int,float) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f"Invalid {key}")
    return float(value)


def _integer(value,key,low,high):
    if type(value) is not int:
        raise ValueError(f"Invalid {key}")
    _number(value,key,low,high)
    return value


def normalize(payload):
    keys = {"panel","features","baseline_feature","failed_candidates","development_end","as_of","database_id",
            "account_run","validation_job","risk","simulation_days","simulations","seed","bootstrap_runs","block",
            "train_dates","rolling_model","jump_intensity","jump_mean","jump_sigma","forward"}
    if not isinstance(payload,dict) or set(payload)-keys:
        raise ValueError("Unsupported research review fields")
    result = {"as_of":aware_timestamp(payload.get("as_of") or datetime.now(timezone.utc)).isoformat(),
              "seed":_integer(payload.get("seed",42),"seed",0,2**32-1),
              "train_dates":_integer(payload.get("train_dates",60),"train_dates",10,252),
              "block":_integer(payload.get("block",10),"block",1,120),
              "bootstrap_runs":_integer(payload.get("bootstrap_runs",512),"bootstrap_runs",32,2048),
              "simulations":_integer(payload.get("simulations",0),"simulations",0,2500),
              "simulation_days":_integer(payload.get("simulation_days",63),"simulation_days",1,252),
              "jump_intensity":_number(payload.get("jump_intensity",.02),"jump_intensity",0,1),
              "jump_mean":_number(payload.get("jump_mean",-.035),"jump_mean",-.25,.25),
              "jump_sigma":_number(payload.get("jump_sigma",.025),"jump_sigma",0,.25)}
    if pd.Timestamp(result["as_of"]) > pd.Timestamp.now(tz="UTC"):
        raise ValueError("Study cutoff cannot be in the future")
    if "panel" in payload:
        result["panel"] = source_path(payload['panel']).relative_to(ROOT.parent).as_posix()
        features = payload.get("features")
        if (not isinstance(features,list) or not 1 <= len(features) <= 6
                or any(not isinstance(name,str) or not NAME.fullmatch(name) or name in RESERVED for name in features)
                or len(set(features)) != len(features)):
            raise ValueError("Declare 1–6 distinct feature columns")
        baseline = payload.get("baseline_feature",features[0])
        family = payload.get("failed_candidates",[])
        from research_methods import candidate_names
        if (baseline not in features or not isinstance(family,list) or len(family)>100
                or any(not isinstance(name,str) or not name.strip() or len(name)>100 for name in family)
                or len(set(family))!=len(family) or set(family)&set(candidate_names(features))):
            raise ValueError("Invalid baseline or failed candidate IDs")
        end = aware_timestamp(payload.get("development_end"))
        if end >= pd.Timestamp(result["as_of"]):
            raise ValueError("Development cutoff must precede the review cutoff")
        rolling = payload.get("rolling_model",True)
        if type(rolling) is not bool:
            raise ValueError("rolling_model must be a Boolean")
        result.update(features=features,baseline_feature=baseline,failed_candidates=family,
                      development_end=end.isoformat(),rolling_model=rolling)
    for key, pattern in (("account_run",RUN_ID),("validation_job",re.compile(r"[0-9a-f]{12}"))):
        if key in payload:
            value = payload[key]
            if not isinstance(value,str) or not pattern.fullmatch(value):
                raise ValueError(f"Invalid {key}")
            result[key] = value
    if "database_id" in payload:
        from subdatabases import database
        result["database_id"] = database(payload["database_id"])["id"]
    if "risk" in payload:
        risk = payload["risk"]
        allowed = {"returns","metadata","max_weight","industry_cap","min_beta","max_beta","pca_components","shrinkage"}
        if not isinstance(risk,dict) or set(risk)-allowed:
            raise ValueError("Invalid risk options")
        result["risk"] = {"as_of":result["as_of"],"max_weight":_number(risk.get("max_weight",.35),"max_weight",.01,1),
                          "industry_cap":_number(risk.get("industry_cap",.5),"industry_cap",.01,1),
                          "min_beta":_number(risk.get("min_beta",0),"min_beta",-20,20),
                          "max_beta":_number(risk.get("max_beta",1.5),"max_beta",-20,20),
                          "pca_components":_integer(risk.get("pca_components",2),"pca_components",1,20),
                          "shrinkage":_number(risk.get("shrinkage",.15),"shrinkage",0,1)}
        if result["risk"]["min_beta"] > result["risk"]["max_beta"]:
            raise ValueError("Invalid Beta bounds")
        for name in ("returns","metadata"):
            result['risk'][name] = source_path(risk.get(name)).relative_to(ROOT.parent).as_posix()
    if "forward" in payload:
        forward = payload["forward"]
        if (not isinstance(forward,dict) or set(forward)!={"observation_id","outcomes","source_snapshot"}
                or not isinstance(forward["observation_id"],str) or not re.fullmatch(r"[0-9a-f]{64}",forward["observation_id"])
                or not isinstance(forward["source_snapshot"],str) or not forward["source_snapshot"].strip()):
            raise ValueError("Forward observation requires an ID, outcome file and snapshot identity")
        result['forward'] = {**forward,'outcomes':source_path(forward['outcomes']).relative_to(ROOT.parent).as_posix()}
    if result["simulations"] and "account_run" not in result:
        raise ValueError("Account simulations require a previously completed account")
    if not set(result)&{"panel","database_id","account_run","validation_job","risk","forward"}:
        raise ValueError("Select a database, input panel, existing run or forward evidence")
    return result


def seal_inputs(options):
    files = [options['panel']] if 'panel' in options else []
    if 'risk' in options:
        files.extend(options['risk'][key] for key in ('returns','metadata'))
    if 'forward' in options:
        files.append(options['forward']['outcomes'])
    return {name:digest(source_path(name)) for name in sorted(set(files))}


def date_column(series):
    def parse(value):
        try:
            return aware_timestamp(value)
        except (TypeError,ValueError,OverflowError):
            return pd.NaT
    return pd.to_datetime(series.map(parse),utc=True)


def audit_panel(frame, options):
    missing = sorted((RESERVED | set(options["features"])) - set(frame))
    report = {"input_rows":len(frame),"missing_columns":missing,"scope":"caller-supplied vintages and clocks",
              "vendor_publication_certified":False}
    if missing:
        return report | {"status":"incomplete","admitted_rows":0}, None
    if frame.empty or len(frame)>50000:
        raise ValueError("Factor panel must contain 1 to 50,000 rows")
    frame=frame.copy()
    for name in TIMES:
        frame[name]=date_column(frame[name])
    feature_clocks = [name for name in TIMES if name not in {'label_end','label_available_at'}]
    clocks = frame[feature_clocks].notna().all(axis=1)
    complete_text = frame[list(TEXT)].notna().all(axis=1) & frame[list(TEXT)].fillna("").astype(str).apply(
        lambda field: field.str.strip().ne("")).all(axis=1)
    no_duplicates = ~frame.duplicated(["instrument","decision_at"],keep=False)
    feature_order = ((frame.effective_at <= frame.available_at) &
                     (frame.available_at <= frame.decision_at) &
                     (frame.adjustment_available_at <= frame.decision_at) &
                     (frame.corporate_action_available_at <= frame.decision_at))
    membership_order = ((frame.member_available_at<=frame.decision_at) &
                        (frame.member_effective_from<=frame.decision_at) &
                        (frame.decision_at<frame.member_effective_to))
    cutoff = pd.Timestamp(options['as_of'])
    label_order = ((frame.decision_at<frame.label_end)&
                   (frame.label_end<=frame.label_available_at)&
                   (frame.label_available_at<=cutoff))
    price_basis = frame.price_basis.isin(["raw","pit_adjusted"])
    corp_action = frame.corporate_action_status.isin(["none_known_as_of","accounted_as_of"])
    members = frame.member.map(lambda value: isinstance(value,(bool,np.bool_)) and value)
    numeric = frame[[*options["features"],"label"]].apply(pd.to_numeric,errors="coerce")
    feature_numeric = np.isfinite(numeric[options['features']]).all(axis=1)
    checks = {"clocks":clocks,"vintage":complete_text,"unique":no_duplicates,
              "decision_cutoff":frame.decision_at<=cutoff,
              "feature_and_corporate_action_clock":feature_order,"historical_membership_clock":membership_order,
              "price_basis":price_basis,"corporate_action_status":corp_action,"membership":members,"numeric":feature_numeric}
    mask = pd.DataFrame(checks).all(axis=1)
    if frame.loc[mask,'price_basis'].nunique() > 1:
        return report | {'status':'mixed_price_basis','admitted_rows':0}, None
    label_ready = label_order & np.isfinite(numeric['label'])
    pending = (frame.decision_at < frame.label_end) & (frame.label_end <= frame.label_available_at) & (
        frame.label_available_at > cutoff)
    missing = mask & ~label_ready & ~pending
    complete = mask.all() and not missing.any() and (mask & label_ready).any()
    report.update(admitted_rows=int(mask.sum()),observed_label_rows=int((mask & label_ready).sum()),
                  pending_label_rows=int((mask & pending).sum()),invalid_label_rows=int(missing.sum()),
                  failed_checks={name:int((~valid).sum()) for name,valid in checks.items()},
                  status='declared_evidence_pass' if complete else ('partial' if mask.any() else 'blocked'))
    frame[options['features']] = numeric[options['features']].astype(float)
    frame['label'] = numeric['label'].where(label_ready).astype(float)
    frame['label_available_at'] = frame.label_available_at.where(label_ready)
    admitted=frame.loc[mask].sort_values(['decision_at','instrument']).reset_index(drop=True)
    return report, admitted


def _expose(tracker, run, start, end, scope, source_sha256):
    """Atomically record local review exposure before any fit or hypothesis scores."""
    with tracker.connect() as connection:
        connection.execute("""CREATE TABLE IF NOT EXISTS research_exposure_v1 (
            run_id TEXT NOT NULL, scope TEXT NOT NULL, starts TEXT NOT NULL, ends TEXT NOT NULL,
            data_sha256 TEXT NOT NULL, PRIMARY KEY(run_id,scope))""")
        connection.execute("BEGIN IMMEDIATE")
        previous=connection.execute("""SELECT run_id,starts,ends FROM research_exposure_v1
              WHERE scope=? AND run_id<>? AND starts<=? AND ends>=? ORDER BY starts""",
                                    (scope,run,end,start)).fetchall()
        connection.execute("INSERT OR IGNORE INTO research_exposure_v1 VALUES (?,?,?,?,?)",
                           (run,scope,start,end,source_sha256))
    return {"start":start,"end":end,"prior_overlaps":len(previous),"overlapping_runs":sorted({row[0] for row in previous}),
            "scope":scope,"independent_holdout_certified":False}


def database_review(identifier):
    from data_access import source_status
    from data_safety import research_contract
    from subdatabases import database
    source = database(identifier)
    details = source_status(source["provider"])
    checks = {"clock":"available for independently timestamped input",
              "price_adjustment":"partial" if details.get("bigquant_reference") else "requires_source_evidence",
              "membership":"partial" if details.get("auxiliary") or details.get("bigquant_reference") else "unknown",
              "corporate_actions":"vendor_vintage_required","publication_availability":"not_certified"}
    contract=research_contract(source['provider'])
    return {'database_id':identifier,'catalog_id':details.get('catalog_id',source.get('catalog_id')),'checks':checks,
            'source_contract':contract,'coverage':[source.get('first_day'),source.get('last_day')],'status':'partial'}


def _read_account(identifier):
    path=resolve_run(identifier.removeprefix("mlflow:"))
    if identifier.startswith("local:"):
        file=path/"report.csv"
        account=pd.read_csv(file,index_col=0,parse_dates=True)
    else:
        file=path/"artifacts/portfolio_analysis/report_normal_1day.pkl"
        account=pd.read_pickle(file)
    if (not isinstance(account.index,pd.DatetimeIndex) or account.index.hasnans
            or not account.index.is_unique or not account.index.is_monotonic_increasing):
        raise ValueError("Native account timeline is invalid")
    return file,account


def forward_evaluate(params, cutoff, load, tracker, job_id):
    path = source_path(params["outcomes"])
    seal = digest(path)
    outcomes = load(params["outcomes"])
    if digest(path) != seal:
        raise ValueError("Forward input changed during the review")
    for column in ("observed_at","available_at"):
        outcomes[column] = date_column(outcomes[column])
    returns = pd.to_numeric(outcomes["realized_return"],errors="coerce")
    if (outcomes.empty or outcomes.instrument.isna().any()
            or outcomes.instrument.astype(str).str.strip().eq('').any()
            or outcomes.duplicated(['instrument','observed_at']).any()
            or outcomes[['observed_at','available_at']].isna().any().any()
            or (outcomes.available_at < outcomes.observed_at).any() or (outcomes.available_at > cutoff).any()
            or not np.isfinite(returns).all()):
        raise ValueError("Forward file contains unrealized, unavailable or invalid outcomes")
    with tracker.connect() as db:
        registry=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='forward_signal'").fetchone()
        frozen=db.execute("SELECT trade_after,registered_at,prediction_sha256,source_snapshot FROM forward_signal WHERE observation_id=?",
                          (params["observation_id"],)).fetchone() if registry else None
        if not frozen:
            raise ValueError("Unknown frozen forward observation")
        if params["source_snapshot"] != frozen[3]:
            raise ValueError("Forward outcomes do not match the frozen source snapshot")
        if (outcomes.observed_at < aware_timestamp(frozen[0])).any() or (outcomes.observed_at <= aware_timestamp(frozen[1])).any():
            raise ValueError("Forward outcome predates the frozen evaluation window")
        db.execute("""CREATE TABLE IF NOT EXISTS forward_outcome_v1 (
                   observation_id TEXT NOT NULL, source_snapshot TEXT NOT NULL, sha256 TEXT NOT NULL,
                   job_id TEXT NOT NULL, PRIMARY KEY(observation_id,source_snapshot))""")
        db.execute('''CREATE TABLE IF NOT EXISTS forward_realized_points_v1 (
            observation_id TEXT NOT NULL, instrument TEXT NOT NULL, observed_at TEXT NOT NULL,
            available_at TEXT NOT NULL, realized_return REAL NOT NULL,
            PRIMARY KEY(observation_id,instrument,observed_at))''')
        db.execute("BEGIN IMMEDIATE")
        prior=db.execute("SELECT sha256 FROM forward_outcome_v1 WHERE observation_id=? AND source_snapshot=?",
                         (params["observation_id"],params["source_snapshot"])).fetchone()
        if prior and prior[0]!=seal:
            raise ValueError("Outcome snapshot ID is already bound to different bytes")
        db.execute("INSERT OR IGNORE INTO forward_outcome_v1 VALUES (?,?,?,?)",
                   (params["observation_id"],params["source_snapshot"],seal,job_id))
        before=db.total_changes
        for instrument, observed, available, pnl in zip(outcomes.instrument,outcomes.observed_at,outcomes.available_at,returns):
            coordinates=(params['observation_id'],str(instrument),observed.isoformat())
            values=(available.isoformat(),float(pnl))
            original=db.execute('''SELECT available_at,realized_return FROM forward_realized_points_v1
                WHERE observation_id=? AND instrument=? AND observed_at=?''',coordinates).fetchone()
            if original and original!=values:
                raise ValueError("Forward observation is immutable once recorded")
            db.execute("INSERT OR IGNORE INTO forward_realized_points_v1 VALUES (?,?,?,?,?)",(*coordinates,*values))
        new_points=db.total_changes-before
        total=db.execute("SELECT count(*) FROM forward_realized_points_v1 WHERE observation_id=?",
                         (params['observation_id'],)).fetchone()[0]
    return {"status":"registered_after_freeze","rows":len(outcomes),"new_points":new_points,"cumulative_points":total,
            "mean_realized_return":float(returns.mean()),
            "prediction_sha256":frozen[2],"outcome_sha256":seal,"vendor_independence_certified":False}


def execute(options, output):
    from research_methods import candidate_names, causal_model_check, factor_diagnostics, market_regimes, rank_features, risk_proposal, simulated_paths

    output=Path(output)
    tracker=ExperimentTracker(DEFAULT_LEDGER)
    evidence={}
    frames={}
    cutoff=pd.Timestamp(options["as_of"])

    def load(handle):
        path=source_path(handle)
        if path not in frames:
            seal=digest(path)
            name=path.relative_to(ROOT.parent).as_posix()
            if name in options.get('input_sha256',{}) and options['input_sha256'][name]!=seal:
                raise ValueError('Research input changed after the request was sealed')
            tracker.artifact(output.name,"research_review","input",path)
            frame=pd.read_csv(path) if path.suffix.lower()==".csv" else pd.read_parquet(path)
            if digest(path)!=seal:
                raise ValueError("Research input changed during the review")
            frames[path]=frame
            evidence[path.relative_to(ROOT.parent).as_posix()]=seal
        return frames[path].copy()

    report={"schema_version":1,"kind":"research_review","as_of":options["as_of"],"evidence":evidence,
            "data_quality":{},"artifacts":[],"financial_verification":{"prediction_status":"not_requested","account_status":"not_requested"}}
    if "database_id" in options:
        report["data_quality"]["database"]=database_review(options["database_id"])
    if "panel" in options:
        planned=candidate_names(options["features"])+options["failed_candidates"]
        governance={"candidate_family":planned,"declared_failed":options["failed_candidates"]}
        report["governance"]=governance
        tracker.record(output.name,"research_review","candidate_universe",**governance)
        raw=load(options["panel"])
        quality,panel=audit_panel(raw,options)
        report["data_quality"]["panel"]=quality
        tracker.record(output.name,'research_review','panel_admission',**quality)
        if panel is not None and not panel.empty:
            exposure_end = max(panel.decision_at.max(),panel.label_available_at.max())
            prior=_expose(tracker,output.name,panel.decision_at.min().isoformat(),exposure_end.isoformat(),
                          'declared_panel',evidence[options['panel']])
            from ml_governance import known_exposures
            try:
                history = known_exposures(output)
                lower,upper = prior['start'][:10],prior['end'][:10]
                prior['legacy_ml_overlaps'] = sum(entry['range'][0]<=upper and entry['range'][1]>=lower for entry in history)
            except (ValueError,OSError,TypeError,KeyError):
                prior['legacy_ml_status']='incomplete_metadata'
            governance['historical_exposure']=prior
            ranked=rank_features(panel,options['features'])
            factor,daily=factor_diagnostics(panel,options,ranked)
            prediction_status = 'calculated' if daily[factor['baseline']].notna().any() else 'insufficient_observed_labels'
            report['financial_verification'].update(prediction_status=prediction_status,factor_prediction=factor)
            test=factor['out_of_development_rank_ic']
            governance['tested_candidates']=[row['candidate'] for row in test.get('contrasts',[]) if row['status']=='tested']
            tracker.record(output.name,'research_review','evaluation',exposure=prior,
                           tested=governance['tested_candidates'],planned=planned)
            daily.to_csv(output/"factor_rank_ic.csv")
            report["artifacts"].append("factor_rank_ic.csv")
            if options["rolling_model"]:
                model,model_daily=causal_model_check(panel,options,ranked)
                report["financial_verification"]["walk_forward_prediction"]=model
                model_daily.to_csv(output/"walk_forward_ic.csv",index=False)
                report["artifacts"].append("walk_forward_ic.csv")
        else:
            report["financial_verification"]["prediction_status"]="blocked_by_data_quality"
    if "account_run" in options:
        path,account=_read_account(options["account_run"])
        tracker.artifact(output.name,"research_review","existing_account",path)
        days=account.index.tz_localize("Asia/Shanghai") if account.index.tz is None else account.index
        if (days==days.normalize()).all():
            days=days+pd.Timedelta(hours=15)
        prior=account.loc[days<=cutoff]
        if prior.empty or not np.isfinite(prior[["return","cost"]]).all().all() or (prior.cost<0).any():
            raise ValueError("Account has no eligible finite realized rows")
        report["financial_verification"].update(account_status="calculated",account={
            "run_id":options["account_run"],"days":len(prior),
            "gross_return":float((1+prior["return"]).prod()-1),
            "net_return":float((1+prior["return"]-prior.cost).prod()-1),
            "sum_reported_cost_fractions":float(prior.cost.sum()),
            "net_drawdown":float(((1+prior["return"]-prior.cost).cumprod()/
                                  (1+prior["return"]-prior.cost).cumprod().cummax().clip(lower=1)-1).min())})
        if "bench" in prior and np.isfinite(prior["bench"]).all():
            report["market_regimes"]=market_regimes(prior)
        if options["simulations"]:
            report["random_scenarios"]=simulated_paths(prior["return"]-prior.cost,options)
    if "validation_job" in options:
        folder=ROOT/"jobs"/options["validation_job"]
        state=read_object(folder/"job.json")
        if state.get("kind")!="strategy_validation" or state.get("status")!="success":
            raise ValueError("An existing successful strategy validation is required")
        previous=read_object(folder/"result.json")
        tracker.artifact(output.name,"research_review","validation",folder/"result.json")
        report["robustness"]={"job_id":folder.name, **{key:previous[key] for key in
            ("mode","walk_forward","stress","scenarios","optimization_surface","bar_permutation",
             "baseline_reconciliation","selection_diagnostics","paired_stationary","admission_state",
             "checks","windows","stages","feedback") if key in previous}}
    if "risk" in options:
        risk=options["risk"]
        returns=load(risk["returns"]).set_index("time")
        returns.index=date_column(pd.Series(returns.index)).array
        if returns.index.hasnans or not returns.index.is_unique or not returns.index.is_monotonic_increasing:
            raise ValueError("Risk returns require unique timestamped rows")
        if not 2<=len(returns.columns)<=50:
            raise ValueError("Risk universe must contain 2–50 instruments")
        meta=load(risk["metadata"])
        meta["available_at"]=date_column(meta.available_at)
        if meta.available_at.isna().any():
            raise ValueError("Risk metadata lacks explicitly timezone-aware availability")
        meta["beta"]=pd.to_numeric(meta.beta,errors="raise")
        risk_report,weights=risk_proposal(returns.apply(pd.to_numeric,errors="raise"),meta,risk)
        weights.to_csv(output/"risk_weights.csv",index=False)
        report["risk_proposals"]=risk_report
        report["artifacts"].append("risk_weights.csv")
    if "forward" in options:
        report["forward"]=forward_evaluate(options["forward"],cutoff,load,tracker,output.name)
    quality=[item['status'] for item in report['data_quality'].values()]
    if (report.get('robustness',{}).get('admission_state') == 'blocked'
            or any(status in {'blocked','mixed_price_basis','incomplete'} for status in quality)):
        report['admission_state']='blocked'
    elif 'partial' in quality:
        report['admission_state']='partial'
    else:
        report['admission_state']='reviewed'
    report['independent_holdout_certified']=False
    tracker.record(output.name,'research_review','research_decision',admission_state=report['admission_state'],
                   prediction_status=report['financial_verification']['prediction_status'],
                   independent_holdout_certified=False)
    for file in report["artifacts"]:
        tracker.artifact(output.name,"research_review","output",output/file)
    return report
