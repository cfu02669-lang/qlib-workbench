"""Atomic local publishing, JSON value normalization and isolated diagnostics."""
from collections.abc import Mapping
from datetime import date, datetime, time
from pathlib import Path
import json
import math
import os
import tempfile
import threading

import numpy as np
import pandas as pd

_issues = {}
_issue_lock = threading.Lock()


def json_value(value, path='$'):
    if value is None or value is pd.NaT or value is pd.NA:
        return None
    if isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, (float, np.floating)):
        return float(value) if math.isfinite(value) else None
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, np.bool_):
        return bool(value)
    if isinstance(value, np.datetime64):
        return None if np.isnat(value) else pd.Timestamp(value).isoformat()
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Mapping):
        return {str(k): json_value(v, f'{path}.{k}') for k, v in value.items()}
    if isinstance(value, (list, tuple, np.ndarray)):
        return [json_value(v, f'{path}[{i}]') for i, v in enumerate(value)]
    raise ValueError(f'{path}: 不支持导出的类型 {type(value).__name__}')


def atomic_text(path, text, encoding='utf-8'):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='.' + path.name + '.', suffix='.tmp', dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, 'w', encoding=encoding, newline='') as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def atomic_json(path, value):
    atomic_text(path, json.dumps(json_value(value), ensure_ascii=False, indent=2, allow_nan=False))


def read_object(path):
    value = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    if not isinstance(value, dict):
        raise ValueError('记录必须为JSON对象')
    clear_issue(path)
    return value


def note_issue(path, error):
    with _issue_lock:
        _issues[str(Path(path).resolve())] = str(error)[:300]


def clear_issue(path):
    with _issue_lock:
        _issues.pop(str(Path(path).resolve()), None)


def diagnostics():
    with _issue_lock:
        for name in list(_issues):
            if not Path(name).exists():
                _issues.pop(name)
        return [{'path': name, 'error': message} for name, message in sorted(_issues.items())]
