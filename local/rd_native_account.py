"""Native Qlib account adapter for frozen, close-time research target tables."""
from pathlib import Path

import numpy as np
import pandas as pd

from storage import atomic_json


def opening_capacity(participation):
    """Use only prior session volume. Missing or nonpositive history gives zero capacity."""
    if not 0 < participation <= 1:
        raise ValueError("Invalid participation")
    return f"If(Ref($volume, 1) > 0, Ref($volume, 1), 0) * {participation}"


def scheduled_targets(targets, calendar, start, end, horizon, delay=0):
    """A close at t can first affect the next session's open."""
    dates = calendar[(calendar >= pd.Timestamp(start)) & (calendar <= pd.Timestamp(end))]
    indices = calendar.get_indexer(dates)
    signal = pd.DataFrame(np.nan, index=calendar, columns=targets.columns)
    for step in range(0, len(indices), horizon):
        execution_index = indices[step] + delay
        source_index = indices[step] - 1
        if source_index < 0 or execution_index >= len(calendar):
            raise ValueError("Calendar cannot support the declared lag")
        signal.loc[calendar[execution_index - 1]] = targets.loc[calendar[source_index]]
    return signal


def _run_account(targets, provider, settings, output, *, fee_multiple=1, delay=0, participation=1,
                 slippage_bps=0):
    import qlib
    from qlib.backtest import backtest
    from qlib.contrib.strategy.signal_strategy import WeightStrategyBase
    from qlib.data import D

    from settlement import SettlementExecutor, build_settlements, performance

    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    qlib.init(provider_uri=str(provider), region="us", kernels=1,
              expression_cache=None, dataset_cache=None)
    calendar = pd.DatetimeIndex(D.calendar(freq="day"))
    if (targets.index.has_duplicates or not targets.index.is_monotonic_increasing
            or not np.isfinite(targets.to_numpy()).all() or (targets < 0).any().any()
            or (targets.sum(axis=1) > settings["gross"] + 1e-9).any()):
        raise ValueError("Native target contract violated")
    plan = scheduled_targets(targets, calendar, settings["start"], settings["end"],
                             settings["horizon"], delay)
    signal = plan.stack(future_stack=True).dropna().rename("score")
    signal.index.names = ["datetime", "instrument"]

    class FrozenTargets(WeightStrategyBase):
        def generate_target_weight_position(self, score, current, trade_start_time, trade_end_time):
            return score[score > 0].to_dict()

    strategy = FrozenTargets(signal=signal, risk_degree=1)
    class ResearchExecutor(SettlementExecutor):
        def __init__(self, **kwargs):
            self.requested_orders = []
            super().__init__(**kwargs)

        def _collect_data(self, trade_decision, level=0):
            for order in trade_decision.get_decision():
                self.requested_orders.append({
                    "date": pd.Timestamp(order.start_time).strftime("%Y-%m-%d"),
                    "symbol": order.stock_id, "direction": int(order.direction),
                    "requested_adjusted_qty": float(order.amount)})
            return super()._collect_data(trade_decision, level)
    executor = ResearchExecutor(time_per_step="day", generate_portfolio_metrics=True)
    slip = slippage_bps / 10000
    price = "open" if not slip else (f"$open * {1+slip}", f"$open * {1-slip}")
    exchange = {"freq": "day", "codes": list(targets.columns), "deal_price": price,
                "limit_threshold": None, "open_cost": settings["fee"] * fee_multiple,
                "close_cost": settings["fee"] * fee_multiple, "min_cost": 0,
                "trade_unit": 1,
                "volume_threshold": ("current", opening_capacity(participation))}
    portfolios, _ = backtest(start_time=settings["start"], end_time=settings["end"],
                            strategy=strategy, executor=executor, account=settings["cash"],
                            benchmark=pd.Series(0., index=calendar[(calendar >= pd.Timestamp(settings["start"]))
                                                                  & (calendar <= pd.Timestamp(settings["end"]))]),
                            exchange_kwargs=exchange)
    report, positions = portfolios["1day"]
    statements, trades = build_settlements(report, positions, executor.executions, [], settings["cash"])
    report.to_csv(output / "report.csv")
    targets.to_csv(output / "targets.csv", index_label="date")
    pd.to_pickle(positions, output / "positions.pkl")
    atomic_json(output / "orders_and_fills.json", executor.executions)
    atomic_json(output / "requested_orders.json", executor.requested_orders)
    atomic_json(output / "statements.json", statements)
    stats = performance(report, settings["cash"], trades)
    requested = sum(row["requested_adjusted_qty"] for row in executor.requested_orders)
    filled = sum(row["adjusted_qty"] for row in executor.executions)
    summary = {"engine": "qlib_native_account", "settings": settings, "fee_multiple": fee_multiple,
               "capacity_basis": "previous_session_volume", "delay_sessions": delay, "participation": participation, "slippage_bps": slippage_bps,
               "ledger_complete": True, "fill_quantity_ratio": filled / requested if requested else None,
               "performance": stats, "execution_records": len(executor.executions),
               "requested_orders": len(executor.requested_orders),
               "cash_reconciled": True, "signal_clock": "previous-session-close to next-open",
               "independent": False}
    atomic_json(output / "summary.json", summary)
    return (report["return"] - report["cost"]).rename(output.name), summary


def run_account(targets, provider, settings, output, *, resume=None, **scenario):
    from rd_records import run_checkpointed_account
    return run_checkpointed_account(targets, provider, settings, output, scenario, _run_account, resume)

