"""重连退避策略（任务包：1、2、4、8 秒，之后最多 30 秒，可有小幅 jitter）。

纯函数实现，便于注入 fake 时钟验证，不真的等待几十秒。
"""

from __future__ import annotations

import random
from collections.abc import Callable

_JITTER_FRACTION = 0.2


def _base_delay(attempt: int) -> float:
    """attempt（从 1 开始）：1,2,4,8 之后封顶 30 秒。"""
    if attempt <= 4:
        return float(2 ** (attempt - 1))
    return 30.0


def next_backoff_seconds(
    attempt: int,
    *,
    jitter: Callable[[float], float] | None = None,
) -> float:
    """按 attempt 计算退避秒数；jitter 提供确定性覆盖（测试用）。"""
    base = _base_delay(attempt)
    if jitter is not None:
        return jitter(base)
    frac = _JITTER_FRACTION * 0.5
    return base * (1.0 + random.uniform(-frac, frac))


def plain_backoff(attempt: int) -> float:
    """无 jitter 版本，供测试精确断言退避序列。"""
    return _base_delay(attempt)
