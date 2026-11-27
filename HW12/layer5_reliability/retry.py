#!/usr/bin/env python3
"""重試：只在「暫時性」錯誤上重試，而且要有上限。

429 / 503 重試是對的。400 / 401 重試只是把同樣的錯送五次。
指數退避 + jitter，避免所有 client 在同一毫秒一起重送。

注意：串流開始後不能再重試（已經吐出去的字收不回來），
所以重試要包在「建立請求」之前。write_file 也不能盲目重試，
除非它是冪等的（同一個 path 覆寫同一份內容）。

跑法：
    python test_reliability.py     # 用假 sleep，不真的等
"""
from __future__ import annotations

import random
import time

RETRYABLE_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}


class TransientError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def is_retryable(error: Exception) -> bool:
    return isinstance(error, TransientError) and error.status in RETRYABLE_STATUS


def backoff(attempt: int, base: float = 0.25, cap: float = 4.0, jitter: float = 0.1, rng=None) -> float:
    """attempt 從 0 開始。第 n 次等待 ≈ base * 2**n + 隨機抖動。"""
    rng = rng or random
    delay = min(cap, base * (2**attempt))
    return round(delay + rng.random() * jitter, 3)


def with_retry(fn, attempts: int = 4, base: float = 0.25, cap: float = 4.0,
               sleep=time.sleep, rng=None):
    delays: list[float] = []
    for attempt in range(attempts):
        try:
            return fn(), delays
        except Exception as error:  # noqa: BLE001
            if not is_retryable(error) or attempt == attempts - 1:
                raise
            delay = backoff(attempt, base, cap, rng=rng)
            delays.append(delay)
            sleep(delay)
    raise AssertionError("unreachable")
