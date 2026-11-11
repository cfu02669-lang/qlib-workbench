"""Migrate old form-driven snapshots into visible free-code configuration."""
import hashlib
import json
from pathlib import Path

from code_strategy import EXCHANGE_DEFAULTS
from storage import json_value, read_object


def load_snapshot(folder, run_id=None):
    folder = Path(folder)
    source = folder / 'strategy.py'
    if not source.is_file():
        raise ValueError('该旧记录没有策略源码快照，无法保证复现，请新建策略')
    summary = read_object(folder / 'summary.json')
    settings = dict(summary.get('settings', {}))
    if 'universe_mode' not in settings:
        settings['universe_mode']='code' if settings.get('configuration_mode')=='code' else 'single'
    settings.setdefault('stock',summary.get('stock','SZ000001'))
    code = source.read_text(encoding='utf-8-sig')
    original_hash = hashlib.sha256(code.encode()).hexdigest()
    expected = summary.get('code_sha256')
    if expected and original_hash != expected:
        raise ValueError('历史策略源码与记录哈希不一致，请先核对原文件')
    migrated = settings.get('configuration_mode') != 'code'
    configuration = None
    if migrated:
        kwargs = {key: settings.get(key, default) for key, default in (
            ('stock', summary.get('stock', 'SZ000001')),
            ('short_window', summary.get('short_days', 5)),
            ('long_window', summary.get('long_days', 20)),
        )}
        kwargs['risk_degree'] = settings.get('risk', .95)
        if summary.get('strategy_kind', settings.get('strategy_kind')) == 'rsi':
            kwargs.update(window=int(settings.get('rsi_window', 14)),
                oversold=float(settings.get('rsi_oversold', 30)),
                overbought=float(settings.get('rsi_overbought', 70)),
                exit_rule=settings.get('rsi_exit_rule', 'overbought'),
                max_weight=settings.get('risk', 1.),
                history_start=settings.get('rsi_history_start') or None,
                warmup_sessions=int(settings.get('rsi_warmup_sessions', int(settings.get('rsi_window', 14)) + 1)))
        configuration = {'strategy_kwargs': kwargs,
            'exchange_kwargs': {key: settings.get(key, default) for key, default in EXCHANGE_DEFAULTS.items()}}
        literal = repr(json.dumps(json_value(configuration), ensure_ascii=False))
        code += ('\n\n# 旧回测参数迁移：以下配置来自原始快照，可直接修改。\n'
                 'import json as _snapshot_json\n'
                 f'BACKTEST_CONFIG = _snapshot_json.loads({literal})\n')
    return {'code': code, 'settings': settings, 'name': summary.get('strategy_name', '历史策略'),
            'migrated': migrated, 'configuration': configuration,
            'provenance': {'run_id': run_id, 'original_code_sha256': original_hash,
                           'snapshot_schema_version': 2, 'migrated_from_form': migrated}}
