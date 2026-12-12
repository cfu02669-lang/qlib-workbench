"""Run the Qlib workbench's bundled Daru research engine."""
from __future__ import annotations

import argparse
import hashlib
from dataclasses import fields
from datetime import date
import importlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys

import numpy as np
import pandas as pd

from storage import atomic_json

ROOT = Path(__file__).resolve().parent
VENDOR = ROOT / "vendor" / "daru"
OHLC = ["open", "high", "low", "close"]
STRESSES = ("fee_shock", "slippage_shock", "news_candles_injection",
            "entry_drift", "indicator_variance")
TRADE_MODES = ("permutation", "resampling")


def engine():
    """Expose native Daru APIs (including panel, pairs and carry) in this checkout."""
    os.environ.setdefault("MPLBACKEND", "Agg")
    location = str(VENDOR)
    if location not in sys.path:
        sys.path.insert(0, location)
    module = importlib.import_module("backtester")
    if Path(module.__file__).resolve().parent.parent != VENDOR.resolve():
        raise RuntimeError("另一个 backtester 已加载，请用独立 Python 进程运行 Qlib 验证")
    return module


def bounded_int(value, label, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{label} 须为 {minimum} 至 {maximum} 的整数")
    return value


def normalize(request, *, for_returns_panel=False):
    request = dict(request)
    kind = request.get("mode", "ohlc")
    if kind == "rd_study":
        from rd_experiment import normalize_study
        return normalize_study(request)
    if kind == "rd_shadow":
        from rd_shadow_validation import normalize_shadow
        return normalize_shadow(request)
    result = {
        "mode": kind,
        "seed": bounded_int(request.get("seed", 42), "随机种子", 0, 2**32 - 10001),
        "trade_runs": bounded_int(request.get("trade_runs", 1000), "交易重抽样次数", 0, 10000),
    }
    if kind == 'native_cost':
        identifier=request.get('run_id')
        if not isinstance(identifier,str) or not re.fullmatch(r'local:dual_ma_\d{8}_\d{6}_\d{6}',identifier):
            raise ValueError('原生费用验证需要独立 Qlib 回测记录')
        return {'mode':kind,'run_id':identifier,'seed':result['seed'],
                'bootstrap_runs':bounded_int(request.get('bootstrap_runs',1000),'Bootstrap 次数',1,10000),
                'bootstrap_block':bounded_int(request.get('bootstrap_block',10),'块期望长度',1,250)}
    if kind == "portfolio":
        ids = request.get("run_ids", [])
        if not isinstance(ids, list) or (not for_returns_panel and not 1 <= len(ids) <= 50):
            raise ValueError("请选择 1 至 50 条候选回测，首条为待评估策略")
        if any(not isinstance(i, str) or not re.fullmatch(r"(?:local|mlflow):[A-Za-z0-9_-]+", i) for i in ids):
            raise ValueError("回测记录 ID 无效")
        if len(ids) != len(set(ids)):
            raise ValueError("候选回测记录不能重复")
        result.pop('trade_runs')
        result.pop('seed')
        result.update(run_ids=ids, development_end=date.fromisoformat(request["development_end"]).isoformat(),
                      folds=bounded_int(request.get("folds", 16), "CSCV 分块数", 4, 16))
        if result["folds"] % 2:
            raise ValueError("CSCV 分块数须为偶数")
        if request.get('paired_bootstrap'):
            family=request.get('hypothesis_family')
            if family is not None:
                if (not isinstance(family,list) or not 1<=len(family)<=100 or
                        any(not isinstance(item,str) or not item.strip() for item in family) or
                        len(set(family))!=len(family) or (ids and (ids[0] in family or not set(ids[1:])<=set(family)))):
                    raise ValueError('检验族须列出全部对照候选，允许保留失败候选名称')
                result['hypothesis_family']=family
            result['paired_bootstrap']={'runs':bounded_int(request.get('bootstrap_runs',1000),'Bootstrap 次数',1,10000),
                                        'block':bounded_int(request.get('bootstrap_block',10),'块期望长度',1,250),
                                        'seed':bounded_int(request.get('seed',42),'随机种子',0,2**32-1)}
        return result
    if kind != "ohlc":
        raise ValueError("未知验证模式")
    config = request.get("config", {})
    if not isinstance(config, dict):
        raise ValueError("Daru 配置须为 JSON 对象")
    allowed = {item.name for item in fields(engine().Config)} - {"csv_file", "export_path", "print_equity_curve"}
    if set(config) - allowed:
        raise ValueError("无法从验证任务设置这些字段：" + ", ".join(sorted(set(config) - allowed)))
    windows = config.get("lookback_range", [24, 65])
    if (not isinstance(windows, (list, tuple)) or len(windows) != 2
            or type(windows[0]) is not int or type(windows[1]) is not int
            or not 2 <= windows[0] < windows[1] <= 500):
        raise ValueError("lookback_range 须指定 2 至 500 范围内的递增整数")
    if "mc_runs" in config:
        bounded_int(config["mc_runs"], "Daru 内置蒙特卡洛次数", 1, 10000)
    if config.get("wfo_trigger_val", 63) < 1:
        raise ValueError("WFO 步长必须为正")
    stresses = request.get("stresses", list(STRESSES))
    if not isinstance(stresses, list) or len(stresses) != len(set(stresses)) or not set(stresses) <= set(STRESSES):
        raise ValueError("压力场景须为不重复的内置名称")
    symbol = request.get("symbol", "").strip().upper()
    if not re.fullmatch(r"[A-Z]{2}[0-9]{6}", symbol):
        raise ValueError("股票代码须为 SH600000 或 SZ000001 格式")
    start, end = (date.fromisoformat(request[key]).isoformat() for key in ("start", "end"))
    if start >= end or end >= date.today().isoformat():
        raise ValueError("日期区间无效，结束日须早于今天")
    result.update(symbol=symbol, start=start, end=end, database_id=request.get("database_id") or "legacy_three",
                  config=config, stresses=stresses,
                  bar_runs=bounded_int(request.get("bar_runs", 0), "K线置换次数", 0, 500))
    return result


def init_qlib_source(request):
    import qlib
    from data_access import init_kwargs
    from subdatabases import database

    source = database(request["database_id"])
    if request["start"] < source["first_day"] or request["end"] > source["last_day"]:
        raise ValueError("行情请求超出所选数据库覆盖范围")
    qlib.init(**init_kwargs(source["provider"]))


def close_timestamps(dates):
    return (pd.DatetimeIndex(dates).tz_localize("Asia/Shanghai") + pd.Timedelta(hours=15)).as_unit("s").asi8


def export_qlib_bars(request, destination):
    from qlib.data import D

    columns = OHLC + ["volume"]
    frame = D.features([request["symbol"]], ["$" + name for name in columns],
                       start_time=request["start"], end_time=request["end"], freq="day")
    frame.columns = columns
    # Missing OHLC is a non-tradable bar here. Refuse partially populated bars.
    entirely_missing = frame[OHLC].isna().all(axis=1)
    bars = frame.loc[~entirely_missing].copy()
    if bars.empty or bars[OHLC].isna().any().any():
        raise ValueError("缺少完整日线 OHLC")
    dates = pd.DatetimeIndex(bars.index.get_level_values("datetime"))
    bars.insert(0, "time", close_timestamps(dates))
    bars.to_csv(destination, index=False)
    return {"database_id": request["database_id"], "symbol": request["symbol"],
            "start": request["start"], "end": request["end"], "excluded_missing_bars": int(entirely_missing.sum()),
            "price_basis": "Qlib provider OHLC", "timestamp": "Asia/Shanghai 15:00"}


def qlib_bars(request, destination):
    init_qlib_source(request)
    return export_qlib_bars(request, destination)


def qlib_panel(database_id, symbols, start, end, directory):
    """Export complete Qlib trading-day bars and load the native Daru panel."""
    engine()
    from backtester.panel import load_panel
    from qlib.data import D

    if len(symbols) < 2 or len(symbols) != len(set(symbols)):
        raise ValueError("多资产验证须提供至少两个不同标的")
    if any(not re.fullmatch(r"[A-Z]{2}[0-9]{6}", symbol) for symbol in symbols):
        raise ValueError("股票代码须为 SH600000 或 SZ000001 格式")
    request = {"database_id": database_id, "start": date.fromisoformat(start).isoformat(),
               "end": date.fromisoformat(end).isoformat()}
    init_qlib_source(request)
    days = D.calendar(start_time=request["start"], end_time=request["end"], freq="day")
    directory = Path(directory)
    directory.mkdir(parents=True)
    paths = {symbol: directory / (symbol + ".csv") for symbol in symbols}
    for symbol, path in paths.items():
        export_qlib_bars({**request, "symbol": symbol}, path)
    return load_panel(paths, expected_times=close_timestamps(days))


def trade_diagnostics(values, runs, seed, forex=False):
    from backtester.monte_carlo import run_trade_monte_carlo

    if not runs:
        return {"status": "disabled"}
    if len(values) < 2:
        return {"status": "insufficient", "observations": len(values)}
    return {mode: run_trade_monte_carlo(values, mode=mode, runs=runs, seed=seed,
                                       forex_mode=forex).summary() for mode in TRADE_MODES}


def selection_diagnostics(returns, trials, equity=None, folds=16, frequency=252):
    from backtester import dsr, haircut, pbo

    returns = np.asarray(returns, dtype=float)
    trials = [float(value) for value in trials if np.isfinite(value)]
    sharpe = dsr.sharpe_per_observation(returns)
    result = {"observations": len(returns), "effective_trials": len(trials), "sharpe_per_observation": sharpe}
    if len(returns) >= 3 and np.isfinite(sharpe):
        result["psr"] = dsr.probabilistic_sharpe_ratio(sharpe, returns)
        result["min_track_record_length"] = dsr.min_track_record_length(sharpe, returns)
        if trials:
            result["min_backtest_length"] = dsr.min_backtest_length(len(trials), abs(sharpe))
            result["haircut"] = haircut.haircut_sharpe_ratio(sharpe * math.sqrt(frequency),
                                                            len(returns), len(trials), freq=frequency)
        if len(trials) >= 2:
            result["dsr"] = dsr.deflated_sharpe_ratio(sharpe, trials, returns)
    if equity is not None and equity.shape[1] >= 2 and equity.shape[0] >= folds:
        cscv = pbo.cscv(equity, S=folds)
        result["pbo_cscv"] = {key: cscv[key] for key in ("pbo", "n_splits", "S", "N", "T")}
    else:
        result["pbo_cscv"] = {"status": "insufficient", "required_candidates": 2, "required_bars": folds}
    return result


def run_ohlc(source, out, request, provenance=None, signal=None, bar_strategy=None):
    bt = engine()
    bars = pd.read_csv(source)
    prices = bars[OHLC].to_numpy(dtype=float)
    times = pd.to_numeric(bars["time"], errors="raise")
    if (len(bars) < 100 or not np.isfinite(prices).all() or (prices <= 0).any()
            or not np.isfinite(times).all() or not times.is_monotonic_increasing or times.duplicated().any()
            or (bars.high < bars[["open", "close", "low"]].max(axis=1)).any()
            or (bars.low > bars[["open", "close"]].min(axis=1)).any()):
        raise ValueError("至少需要 100 根按时间排序且 OHLC 有效的 K 线")
    options = dict(request["config"])
    options.setdefault("backtest_candles", len(bars) // 2)
    options.setdefault("oos_candles", (len(bars) - options["backtest_candles"]) // (2 if options.get("use_oos2") else 1))
    options.setdefault("wfo_trigger_val", 63)
    options.setdefault("lookback_range", (24, 65))
    options.setdefault("use_sl", False)
    options.setdefault("use_tp", False)
    options.setdefault("optimize_rrr", False)
    options.setdefault("overfit_report", True)
    options.setdefault("use_monte_carlo", False)
    options.setdefault("funding_fee", 0.0)
    options.setdefault("news_seed", request['seed'])
    options.setdefault("min_trades", 3)
    windows = options["backtest_candles"] + options["oos_candles"] * (2 if options.get("use_oos2") else 1)
    if not 1 <= options["backtest_candles"] or not 1 <= options["oos_candles"] or windows > len(bars):
        raise ValueError("K 线不足以覆盖所选样本内及样本外窗口")
    engine_options = {**options, 'oos_candles': options['oos_candles'] * (2 if options.get('use_oos2') else 1)}
    config = bt.Config(**engine_options, csv_file=str(source), export_path=str(out / "trades.csv"), print_equity_curve=False)
    scenarios = {name: (name,) for name in request["stresses"]}
    # These hooks are process-local. Browser jobs use the built-in signal only.
    previous_signals, previous_stresses = bt.create_raw_signals, bt.ROBUSTNESS_SCENARIOS
    try:
        bt.ROBUSTNESS_SCENARIOS = scenarios
        if signal is not None:
            bt.create_raw_signals = signal
        result = bt.main(config, collect_report=True)
    finally:
        bt.create_raw_signals, bt.ROBUSTNESS_SCENARIOS = previous_signals, previous_stresses

    baseline = {key: value for key, value in result["baseline"].items() if key.startswith("met_")}
    stress = {name: {"is": value["met_is_rb"], "oos1": value["met_oos_rb"]}
              for name, value in result["robustness"].items()}
    report = {"mode": "ohlc", "data": provenance, "bars": len(bars), "baseline": baseline, "stress": stress,
              "input_sha256": hashlib.sha256(source.read_bytes()).hexdigest(), "options": options,
              "execution_model": "Daru OHLC engine", "sampling": {
                  "sharpe": "completed OOS trade returns", "cscv": "baseline IS aligned realized trade PnL by bar"}}
    if (out / 'trades.csv').is_file():
        report['ledger'] = 'trades.csv'
    surfaces = sorted(path.name for path in out.glob('trades.csv.opt_surface.*'))
    if surfaces:
        report['optimization_surface'] = surfaces[0]
    wfo = result["wfo"]
    if wfo is not None:
        returns, equity, scenario_curves, split = wfo
        curves = {"equity": equity, "oos_trade_returns": returns, **scenario_curves}
        np.savez_compressed(out / "wfo_curves.npz", **curves)
        overfit_panel = result["equity_matrix"]
        report["walk_forward"] = {"window_mode": config.wfo_window_mode, "trigger": config.wfo_trigger_mode,
                                  "oos_trade_count": len(returns), "is_split": split, "curves": "wfo_curves.npz"}
        report["trade_monte_carlo"] = trade_diagnostics(returns, request["trade_runs"], request["seed"], config.forex_mode)
        report["selection_diagnostics"] = selection_diagnostics(returns, result["trial_sharpes"], overfit_panel, frequency=1)
    else:
        returns = result["oos_returns"]
        report["trade_monte_carlo"] = trade_diagnostics(returns, request["trade_runs"], request["seed"], config.forex_mode)
        report["selection_diagnostics"] = selection_diagnostics(returns, result["trial_sharpes"], result['equity_matrix'], frequency=1)
    if request["bar_runs"]:
        report["bar_permutation"] = bar_permutation(source, out, config, request, bar_strategy)
    return report


def bar_permutation(source, out, config, request, strategy):
    # Preserve the native runner's exact frozen-strategy semantics and manifest.
    runner = VENDOR / "mc_bar_permutation"
    strategy = strategy or {"kind": "ema-crossover", "lookback": config.default_lb, "parameters": {}}
    permitted = ("account_size", "position_size", "fee_pct", "slippage_pct", "funding_fee", "use_sl",
                 "sl_percentage", "use_tp", "tp_percentage", "forex_mode", "max_hold_bars", "sharpe_mode",
                 "risk_amount", "trade_sessions", "session_start", "session_end", "pip_size", "clamp_results")
    values = {key: getattr(config, key) for key in permitted}
    if strategy["kind"] == "ema-crossover":
        if config.fast_ema_span != 20 or config.trade_sessions or config.clamp_results or config.pip_size != 0.0001:
            raise ValueError("该成交配置需要用 Python 信号回调执行 K 线置换")
        values = {key: value for key, value in values.items() if key not in permitted[-6:]}
        values["position_size"] = 1.0 if config.forex_mode else config.risk_amount
    spec = out / "bar_spec.json"
    atomic_json(spec, {"strategy": strategy, "config": values})
    target = out / "bar_permutation"
    subprocess.run([sys.executable, str(runner / "run.py"), "--input", str(source), "--spec", str(spec),
                    "--output", str(target), "--runs", str(request["bar_runs"]), "--seed", str(request["seed"])],
                   check=True, env={**os.environ, 'MPLBACKEND': 'Agg', 'PYTHONPATH': os.pathsep.join(
                       filter(None, (str(ROOT), str(Path.cwd()), os.environ.get('PYTHONPATH'))))})
    result = json.loads((target / "manifest.json").read_text(encoding="utf-8"))
    return {"manifest": "bar_permutation/manifest.json", **result}


def qlib_returns(folder, run_id):
    if run_id.startswith("local:"):
        frame = pd.read_csv(folder / "report.csv", index_col=0, parse_dates=True)
    else:
        frame = pd.read_pickle(folder / "artifacts" / "portfolio_analysis" / "report_normal_1day.pkl")
    return (frame["return"] - frame["cost"]).rename(run_id)


def portfolio_report(series, request, out):
    from backtester import dsr

    expected_index = series[0].index
    for item in series:
        if (not isinstance(item.index, pd.DatetimeIndex) or not item.index.equals(expected_index)
                or not item.index.is_unique or not item.index.is_monotonic_increasing
                or not np.isfinite(item.to_numpy(dtype=float)).all()):
            raise ValueError("所有候选必须具有完全相同、唯一、递增且无缺失的交易日")
    panel = pd.concat(series, axis=1)
    split = pd.Timestamp(request["development_end"], tz=expected_index.tz)
    is_panel, oos_panel = panel.loc[panel.index <= split], panel.loc[panel.index > split]
    if len(is_panel) < 3 or len(oos_panel) < 3:
        raise ValueError("开发期与样本外均须至少有三个净收益观测")
    panel.to_csv(out / "net_returns.csv")
    trials = [dsr.sharpe_per_observation(is_panel[column]) for column in is_panel]
    result = {"mode": "portfolio", "candidates": list(panel), "development_end": request["development_end"],
            "is_bars": len(is_panel), "oos_bars": len(oos_panel), "returns": "net_returns.csv",
            "selection_diagnostics": selection_diagnostics(oos_panel.iloc[:, 0], trials,
                                                           is_panel.cumsum().to_numpy(), request["folds"]),
            "sample_note": "CSCV uses aligned development daily returns. DSR uses development trial Sharpes "
                           "and the selected candidate's OOS daily returns. No historical independence inferred."}
    family=request.get('hypothesis_family',list(panel.columns[1:]))
    if request.get('paired_bootstrap') and family:
        from research_protocol import paired_stationary
        bootstrap={**request['paired_bootstrap'],'block':min(request['paired_bootstrap']['block'],len(oos_panel))}
        result['paired_stationary']=paired_stationary(oos_panel,baseline=panel.columns[0],
            candidate_ids=family,**bootstrap)
    return result


def execute(request, out):
    out = Path(out).resolve()
    if request["mode"] == "rd_study":
        from rd_study import execute_study
        return execute_study(request, out)
    if request["mode"] == "rd_shadow":
        from rd_shadow_validation import audit_shadow
        return audit_shadow(request, out)
    if request['mode']=='native_cost':
        from job_config import resolve_run
        from native_validation import run_native_cost
        return run_native_cost(request,out,resolve_run(request['run_id']))
    if request["mode"] == "portfolio":
        engine()
        from job_config import resolve_run
        ids = request["run_ids"]
        return portfolio_report([qlib_returns(resolve_run(i.removeprefix("mlflow:")), i) for i in ids], request, out)
    source = out / "ohlc.csv"
    provenance = qlib_bars(request, source)
    return run_ohlc(source, out, request, provenance)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request", type=Path, help="validation request JSON")
    parser.add_argument("output", type=Path, help="new output directory")
    parser.add_argument("--ohlc", type=Path, help="trusted local UNIX-seconds OHLCV CSV")
    parser.add_argument("--signal", help="trusted local causal module:function, accepting dataframe, lookback, parameters")
    portfolio_source = parser.add_mutually_exclusive_group()
    portfolio_source.add_argument('--returns-panel', type=Path, help='aligned date-indexed CSV of net daily returns')
    portfolio_source.add_argument('--factorlab-daily', type=Path, nargs='+',
                                  help='FactorLab daily.parquet ledgers, target first')
    args = parser.parse_args()
    raw = json.loads(args.request.read_text(encoding="utf-8-sig"))
    if args.ohlc:
        raw.update(symbol="SH000001", start="2000-01-01", end="2000-01-02")
    external_portfolio = args.returns_panel or args.factorlab_daily
    request = normalize(raw, for_returns_panel=external_portfolio is not None)
    if external_portfolio and (request['mode'] != 'portfolio' or request['run_ids']):
        parser.error('external ledgers require portfolio mode with no run_ids')
    if (args.ohlc or args.signal) and request["mode"] != "ohlc":
        parser.error("--ohlc and --signal require ohlc mode")
    output = args.output.resolve()
    output.mkdir(parents=True)
    atomic_json(output / "request.json", request)
    if request['mode'] == 'ohlc':
        source = args.ohlc.resolve() if args.ohlc else output / 'ohlc.csv'
        provenance = {'source': str(source)} if args.ohlc else qlib_bars(request, source)
        signal = bar_strategy = None
        if args.signal:
            module, separator, name = args.signal.partition(':')
            if not separator or not module or not name:
                parser.error('--signal requires module:function')
            callback = getattr(importlib.import_module(module), name)
            strategy_parameters = raw.get('strategy_parameters', {})
            if not isinstance(strategy_parameters, dict):
                parser.error('strategy_parameters must be a JSON object')

            def signal(frame, lookback):
                values = np.asarray(callback(frame, lookback, strategy_parameters))
                if values.shape != (len(frame),) or not np.isin(values, [-1, 0, 1]).all():
                    raise ValueError('Signal callback must return one -1, 0 or 1 per bar')
                return values.astype(np.int8)

            bar_strategy = {'kind': 'python-callable', 'callable': args.signal,
                            'lookback': request['config'].get('default_lb', 50), 'parameters': strategy_parameters}
            request['signal'] = bar_strategy
            atomic_json(output / 'request.json', request)
        result = run_ohlc(source, output, request, provenance, signal, bar_strategy)
    elif external_portfolio:
        engine()
        if args.returns_panel:
            source = args.returns_panel.resolve()
            panel = pd.read_csv(source, index_col=0, parse_dates=True)
            if not 1 <= len(panel.columns) <= 50:
                parser.error('--returns-panel requires 1 to 50 return columns')
            series = [panel[column] for column in panel]
            sources = [source]
        else:
            sources = [source.resolve() for source in args.factorlab_daily]
            if len(sources) > 50 or len(set(sources)) != len(sources):
                parser.error('--factorlab-daily accepts up to 50 distinct ledgers')
            series = [pd.read_parquet(source, columns=['net_daily'])['net_daily'].rename(str(source)) for source in sources]
        result = portfolio_report(series, request, output)
        result['sources'] = {str(source): hashlib.sha256(source.read_bytes()).hexdigest() for source in sources}
    else:
        result = execute(request, output)
    atomic_json(output / "result.json", result)


if __name__ == "__main__":
    main()
