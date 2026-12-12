"""Shared closed-bar crossover contract for local and online execution."""
import numpy as np


def ma_cross(values, short, long):
    # Qlib's provider uses float32 observations; keep both paths identical.
    prices=np.asarray(values,dtype=np.float32).astype(float)[-long-1:]
    if not 1<=short<long or len(prices)<long+1 or not np.isfinite(prices).all() or (prices<=0).any():
        raise ValueError('双均线需要long+1根连续有效的已完成K线')
    before=prices[-short-1:-1].mean()-prices[-long-1:-1].mean()
    now=prices[-short:].mean()-prices[-long:].mean()
    return 1 if before<=0 and now>0 else -1 if before>=0 and now<0 else 0
