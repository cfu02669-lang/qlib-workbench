"""Local research-time access and fixed-strategy timing checks."""
from pathlib import Path

import pandas as pd

from data_access import source_status

BAR_FIELDS = frozenset('$' + name for name in (
    'open', 'high', 'low', 'close', 'volume', 'amount', 'vwap', 'factor',
    'raw_open', 'raw_high', 'raw_low', 'raw_close', 'raw_volume', 'raw_amount',
    'quality', 'tradable', 'missing_minutes',
))


def shanghai_time(value):
    timestamp = pd.Timestamp(value)
    if pd.isna(timestamp):
        raise ValueError('日期或时间无效')
    if timestamp.tzinfo is not None:
        timestamp = timestamp.tz_convert('Asia/Shanghai').tz_localize(None)
    return timestamp


def completed_bars(instruments, fields, *, start_time, as_of, freq='day'):
    """Read completed bars from the active snapshot, not historical source vintages."""
    from qlib.data import D

    if freq not in ('day', '1min', '5min') or not fields or not set(fields) <= BAR_FIELDS:
        raise ValueError('只接受 day、1min、5min 及基础行情字段')
    if not isinstance(instruments, (list, tuple)):
        raise ValueError('请明确给出股票代码；历史股票池应按时点单独查询')
    cutoff = shanghai_time(as_of)
    start = shanghai_time(start_time)
    end = cutoff
    if freq == 'day':
        end = cutoff.normalize()
        if cutoff < end + pd.Timedelta(hours=15):
            end -= pd.Timedelta(days=1)
        start = start.normalize()
    if start > end:
        return pd.DataFrame(columns=fields, index=pd.MultiIndex.from_arrays([[], []], names=['instrument', 'datetime']))
    return D.features(list(instruments), list(fields), start_time=start, end_time=end, freq=freq)


def membership_as_of(provider, as_of):
    """Query the vendor's effective-date CSI 300 membership for one trading session."""
    status = source_status(provider)
    direct=status.get('bigquant_reference',{}).get('memberships',{}).get('csi300')
    day=shanghai_time(as_of).date().isoformat()
    if direct and day>=direct['first_day']:
        from data_access import bigquant_members_as_of
        return bigquant_members_as_of(day,'csi300',provider=provider)
    auxiliary = status.get('auxiliary', {})
    if auxiliary.get('membership') != 'csi300':
        raise ValueError('当前数据源没有沪深300历史成分参考')
    day = shanghai_time(as_of).date().isoformat()
    if not status['first_day'] <= day <= auxiliary['last_day']:
        raise ValueError(f"历史成分查询范围为 {status['first_day']} 至 {auxiliary['last_day']}")
    root = Path(status['provider'])
    if day not in (root / 'calendars/day.txt').read_text(encoding='utf-8').splitlines():
        raise ValueError('请选择交易日查询历史成分')
    spans = (root / 'instruments/csi300.txt').read_text(encoding='utf-8').splitlines()
    members = {code for code, start, end in (line.split() for line in spans) if start <= day <= end}
    return sorted(members)


def latest_observable(records, *, keys, as_of):
    """Resolve versioned rows by effective session and real availability timestamp."""
    from research_protocol import aware_timestamp
    cutoff = aware_timestamp(as_of)
    frame = records.copy()
    if not keys or len(keys) != len(set(keys)) or set(keys) & {'effective_at', 'available_at'}:
        raise ValueError('Explicit observation keys required')
    for key in ('effective_at','available_at'):
        frame[key] = frame[key].map(aware_timestamp)
    visible = frame.loc[(frame.available_at <= cutoff) & (frame.effective_at <= cutoff)]
    order = [*keys, 'effective_at', 'available_at']
    if visible.duplicated(order).any() or visible[list(keys)].isna().any().any():
        raise ValueError('Ambiguous source vintage or observation key')
    return visible.sort_values(order).drop_duplicates(list(keys), keep='last')


def fixed_strategy_timing(signals, trades, calendar):
    """Check the logged daily signal against the previous trading session."""
    calendar = pd.DatetimeIndex(calendar).normalize()
    by_day = {}
    violations = []
    unverified = 0
    checked = 0
    for signal in signals:
        if not signal.get('signal_date') or not signal.get('trade_date') or signal.get('signal_frequency', 'day') != 'day':
            unverified += 1
            continue
        try:
            day = shanghai_time(signal['trade_date']).normalize()
            signal_day = shanghai_time(signal['signal_date']).normalize()
        except (ValueError, TypeError, OverflowError):
            unverified += 1
            continue
        idx = calendar.searchsorted(day)
        if not 0 < idx < len(calendar) or calendar[idx] != day or calendar[idx - 1] != signal_day:
            violations.append({'trade_day': day.date().isoformat(), 'signal_day': signal_day.date().isoformat()})
        else:
            by_day[day] = signal_day
            checked += 1
    matched_fills = sum(shanghai_time(trade['time']).normalize() in by_day for trade in trades)
    status = 'failed' if violations else 'verified' if checked and not unverified and matched_fills == len(trades) else 'incomplete'
    return {'status': status, 'scope': 'previous_session_daily_signal_only', 'signals_checked': checked,
            'unverified_signals': unverified, 'fills_matched': matched_fills, 'fills_total': len(trades),
            'violations': violations, 'source_vintage_verified': False}


