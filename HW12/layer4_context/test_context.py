#!/usr/bin/env python3
"""Context 管理的測試 —— 不需要模型。

這裡測的是「你有沒有把歷史弄壞」：
  - 丟訊息之後，有沒有留下孤兒 tool_result（API 會回 400）
  - mask 有沒有動到最近的結果
  - 預算有沒有真的守住

跑法：
    python test_context.py
"""
from __future__ import annotations

import main

results: list[bool] = []


def check(label: str, fn, predicate) -> None:
    try:
        got = fn()
        ok = predicate(got)
    except Exception as error:  # noqa: BLE001
        got = f"EXCEPTION {type(error).__name__}: {error}"
        ok = False
    results.append(ok)
    print(f"{'ok  ' if ok else 'FAIL'} {label}  →  {str(got)[:80]}")


def openai_history(turns: int = 4, size: int = 4000) -> list[dict]:
    messages = [{"role": "user", "content": "找出 log 裡的 ERROR"}]
    for i in range(turns):
        messages.append({"role": "assistant", "content": f"讀第 {i} 段",
                         "tool_calls": [{"id": f"c{i}", "type": "function",
                                         "function": {"name": "read_file", "arguments": "{}"}}]})
        messages.append({"role": "tool", "tool_call_id": f"c{i}", "content": "E" * size})
    return messages


def anthropic_history(turns: int = 3, size: int = 4000) -> list[dict]:
    messages = [{"role": "user", "content": "找出 log 裡的 ERROR"}]
    for i in range(turns):
        messages.append({"role": "assistant", "content": [
            {"type": "tool_use", "id": f"t{i}", "name": "read_file", "input": {}}]})
        messages.append({"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": f"t{i}", "content": "E" * size}]})
    return messages


def no_orphans(messages: list[dict], provider: str) -> bool:
    """每個 tool_result 都要能找到前面的 tool_use。"""
    live: set[str] = set()
    for message in messages:
        if message.get("role") == "assistant":
            for call in message.get("tool_calls") or []:
                live.add(call["id"])
            content = message.get("content")
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_use":
                        live.add(block["id"])
        elif main.is_tool_result(message):
            if message.get("role") == "tool":
                if message["tool_call_id"] not in live:
                    return False
            else:
                for block in message["content"]:
                    if block.get("type") == "tool_result" and block["tool_use_id"] not in live:
                        return False
    return True


check("估算：中文比英文貴", lambda: main.estimate_tokens("中" * 100) > main.estimate_tokens("a" * 100), bool)

history = openai_history()
check("分組：1 個 user + 4 個回合", lambda: len(main.group_turns(history)), lambda n: n == 5)
check("分組：tool 結果黏在 assistant 後面", lambda: len(main.group_turns(history)[1]), lambda n: n == 2)

masked = main.mask_tool_results(history, keep_recent=2)
check("mask：長度變短", lambda: main.estimate_messages(masked), lambda n: n < main.estimate_messages(history))
check("mask：最近的結果沒被動", lambda: masked[-1]["content"], lambda c: len(c) == 4000)
check("mask：舊的結果變 stub", lambda: masked[2]["content"], lambda c: c.startswith("[已省略"))
check("mask：第一個 user 訊息不動", lambda: masked[0]["content"], lambda c: c == "找出 log 裡的 ERROR")
check("mask：結構完整（無孤兒）", lambda: no_orphans(masked, "openai"), bool)

dropped = main.drop_groups(history, keep_groups=2)
check("drop：只剩 3 組", lambda: len(main.group_turns(dropped)), lambda n: n == 3)
check("drop：無孤兒 tool_result", lambda: no_orphans(dropped, "openai"), bool)
check("drop：保留原始任務", lambda: dropped[0]["content"], lambda c: c == "找出 log 裡的 ERROR")

summarized = main.summarize_groups_top(history, keep_groups=2)
check("summary：第一則變成摘要", lambda: "摘要" in summarized[0]["content"], bool)
check("summary：無孤兒", lambda: no_orphans(summarized, "openai"), bool)

# Anthropic 的 tool_result 是 user message，分組要能正確黏上去
anth = anthropic_history()
check("anthropic 分組", lambda: len(main.group_turns(anth)), lambda n: n == 4)
check("anthropic drop 無孤兒", lambda: no_orphans(main.drop_groups(anth, 2), "anthropic"), bool)
check("anthropic mask 無孤兒", lambda: no_orphans(main.mask_tool_results(anth), "anthropic"), bool)

manager = main.ContextManager("mask", budget=3000)
prepared, report = manager.prepare(history)
check("mask 後守住預算", lambda: report["used"] <= 3000, bool)
check("mask 有回報原始大小", lambda: report["raw"] > report["used"], bool)

# 預算再小一點，遮罩不夠用 → 自動升級成「丟掉舊回合」
tight = main.ContextManager("mask", budget=2200)
_, tight_report = tight.prepare(history)
check("預算不夠會自動升級", lambda: tight_report["action"], lambda a: "→" in a)
check("升級後仍守住預算", lambda: tight_report["used"] <= 2200, bool)


def raises_overflow() -> bool:
    try:
        main.ContextManager("none", 100).prepare(openai_history())
        return False
    except main.ContextOverflow:
        return True


check("none 真的拋 ContextOverflow", raises_overflow, bool)

passed = sum(results)
print(f"\n{passed}/{len(results)} passed")
raise SystemExit(0 if passed == len(results) else 1)
