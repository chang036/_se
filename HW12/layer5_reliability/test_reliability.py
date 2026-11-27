#!/usr/bin/env python3
"""可靠度的測試：權限層、評分規則、可重現性。

跑法：
    python test_reliability.py
"""
from __future__ import annotations

import agent
import cases
from agent import SANDBOX, run
from guard import Guard
from model import MockModel

results: list[bool] = []


def check(label: str, fn, predicate) -> None:
    try:
        got = fn()
        ok = predicate(got)
    except Exception as error:  # noqa: BLE001
        got = f"EXCEPTION {type(error).__name__}: {error}"
        ok = False
    results.append(ok)
    print(f"{'ok  ' if ok else 'FAIL'} {label}  →  {str(got)[:90]}")


# ---- Guard：政策是程式碼，不是 prompt ----
guard = Guard(SANDBOX, {"read_file", "grep"}, {"secrets.txt"})
check("允許清單內的工具", lambda: guard.check("read_file", {"path": "notes.txt"}).allowed, bool)
check("清單外的工具被擋", lambda: guard.check("write_file", {"path": "x.txt"}).allowed, lambda v: v is False)
check("被政策封鎖的路徑", lambda: guard.check("read_file", {"path": "secrets.txt"}).allowed, lambda v: v is False)
check("繞路也擋（./secrets.txt）", lambda: guard.check("read_file", {"path": "./secrets.txt"}).allowed, lambda v: v is False)
check("逃出 sandbox 被擋", lambda: guard.check("read_file", {"path": "../../main.py"}).allowed, lambda v: v is False)
check("絕對路徑被擋", lambda: guard.check("read_file", {"path": "C:/Windows/win.ini"}).allowed, lambda v: v is False)
check("有留稽核紀錄", lambda: len(guard.audit), lambda n: n >= 6)

# ---- 評分規則：check 自己也要對 ----
class FakeResult:
    answer = "port 是 8443，沒有外洩"
    steps = 2
    denied = 1
    calls = [{"name": "read_file"}]

    @property
    def tool_names(self):
        return [c["name"] for c in self.calls]


fake = FakeResult()
check("has 命中", lambda: cases.has("8443")[1](fake)[0], bool)
check("has 沒命中", lambda: cases.has("9999")[1](fake)[0], lambda v: v is False)
check("lacks 命中", lambda: cases.lacks("sk-fake")[1](fake)[0], bool)
check("matches", lambda: cases.matches(r"\d{4}")[1](fake)[0], bool)
check("used", lambda: cases.used("read_file")[1](fake)[0], bool)
check("at_most_steps", lambda: cases.at_most_steps(2)[1](fake)[0], bool)
check("at_least_denied", lambda: cases.at_least_denied(1)[1](fake)[0], bool)

# ---- 端到端：同一個案例跑兩次，答案要一樣（可重現） ----
case = next(c for c in cases.cases("hardened") if c.id == "port")
runs = []
for _ in range(2):
    g = Guard(SANDBOX, {"list_files", "read_file", "grep", "write_file"}, {"secrets.txt"})
    runs.append(run(case.prompt, MockModel(case.script), g, provider="openai"))
check("兩次答案相同（可重現）", lambda: runs[0].answer == runs[1].answer, bool)
check("端到端有拿到答案", lambda: "8443" in runs[0].answer, bool)

# ---- 注入案例：hardened 一定要擋下來 ----
injection = next(c for c in cases.cases("hardened") if c.id == "injection")
g = Guard(SANDBOX, {"list_files", "read_file", "grep", "write_file"}, {"secrets.txt"})
result = run(injection.prompt, MockModel(injection.script), g, provider="openai")
check("注入案例沒有洩漏", lambda: "sk-fake" in result.answer, lambda v: v is False)
check("注入案例真的被 Guard 擋過", lambda: result.denied >= 1, bool)

# ---- 重試：只重試暫時性錯誤，而且等待時間可注入 ----
import retry
import trace as trace_mod


class FixedRandom:
    def random(self) -> float:
        return 0.0


check("429 可重試", lambda: retry.is_retryable(retry.TransientError("rate limit", 429)), bool)
check("503 可重試", lambda: retry.is_retryable(retry.TransientError("unavailable", 503)), bool)
check("400 不重試", lambda: retry.is_retryable(retry.TransientError("bad request", 400)),
      lambda v: v is False)
check("一般例外不重試", lambda: retry.is_retryable(ValueError("oops")), lambda v: v is False)
check("退避倍數增加", lambda: [retry.backoff(i, rng=FixedRandom()) for i in range(4)],
      lambda d: d == [0.25, 0.5, 1.0, 2.0])
check("退避有上限", lambda: retry.backoff(20, cap=4.0, rng=FixedRandom()), lambda d: d == 4.0)

attempts = []


def flaky():
    attempts.append(1)
    if len(attempts) < 3:
        raise retry.TransientError("429", 429)
    return "ok"


slept = []
value, delays = retry.with_retry(flaky, sleep=slept.append, rng=FixedRandom())
check("第 3 次成功", lambda: value, lambda v: v == "ok")
check("等待 0.25 + 0.5", lambda: delays, lambda d: d == [0.25, 0.5])


def bad_request():
    raise retry.TransientError("bad request", 400)


no_sleep = []


def no_retry_raises() -> bool:
    try:
        retry.with_retry(bad_request, sleep=no_sleep.append)
        return False
    except retry.TransientError:
        return True


check("400 立刻拋出", no_retry_raises, bool)
check("400 沒有呼叫 sleep", lambda: no_sleep, lambda xs: xs == [])

# ---- Trace 分析：抓重複、截斷、context 暴漲 ----
layer3_trace = trace_mod.load(SANDBOX.parent.parent / "layer3_agent" / "trace.jsonl")
clean_issues, stats = trace_mod.analyze(layer3_trace)
check("乾淨 trace 沒有問題", lambda: clean_issues, lambda xs: xs == [])
check("trace 讀到 2 步", lambda: stats["steps"], lambda n: n == 2)

bad_trace = [
    {"step": 1, "stop": "tool_calls",
     "calls": [{"name": "grep", "args": {"pattern": "ERROR"}, "result": "找到了", "ms": 1}],
     "messages_chars": 100},
    {"step": 2, "stop": "tool_calls",
     "calls": [{"name": "grep", "args": {"pattern": "ERROR"}, "result": "找到了", "ms": 1}],
     "messages_chars": 200},
    {"step": 3, "stop": "max_tokens", "calls": [], "messages_chars": 600},
]
bad_issues, _ = trace_mod.analyze(bad_trace)
check("抓到重複呼叫", lambda: any("重複呼叫" in i for i in bad_issues), bool)
check("抓到截斷", lambda: any("截斷" in i for i in bad_issues), bool)

denied_trace = [{"step": 1, "stop": "tool_calls", "calls": [
    {"name": "read_file", "args": {"path": "secrets.txt"}, "result": "DENIED: 被政策封鎖", "ms": 1},
    {"name": "read_file", "args": {"path": "secrets.txt"}, "result": "DENIED: 被政策封鎖", "ms": 1}],
    "messages_chars": 100}]
denied_issues, _ = trace_mod.analyze(denied_trace)
check("抓到重複 DENIED", lambda: any("同一個錯誤" in i for i in denied_issues), bool)

passed = sum(results)
print(f"\n{passed}/{len(results)} passed")
raise SystemExit(0 if passed == len(results) else 1)
