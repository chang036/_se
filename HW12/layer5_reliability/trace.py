#!/usr/bin/env python3
"""Trace 分析：agent 的 bug 幾乎都是「第 N 步做了一件奇怪的事」。

eval_report.json 裡每一步都有 trace；layer3_agent/trace.jsonl 是逐行的版本。
這個小工具抓四種病症：重複呼叫、重複錯誤、生成截斷、context 暴漲。

跑法：
    python trace.py ../layer3_agent/trace.jsonl
    python trace.py ../layer3_agent/trace.jsonl --check    # 有問題就 exit 1（可放 CI）
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path


def load(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def analyze(records: list[dict]) -> tuple[list[str], dict]:
    issues: list[str] = []
    calls = Counter()
    errors = Counter()
    truncated = []
    contexts = []

    for record in records:
        contexts.append(record.get("messages_chars", 0))
        if record.get("stop") in ("max_tokens", "length"):
            truncated.append(record["step"])
        for call in record.get("calls", []):
            args = call.get("args")
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    pass
            key = (call["name"], json.dumps(args, sort_keys=True, ensure_ascii=False))
            calls[key] += 1
            result = str(call.get("result") or "")
            if result.startswith(("ERROR", "DENIED")):
                errors[result[:80]] += 1

    for (name, args), count in calls.items():
        if count >= 2:
            issues.append(f"重複呼叫 {name}({args}) 共 {count} 次")
    for message, count in errors.items():
        issues.append(f"同一個錯誤出現 {count} 次：{message[:60]}")
    if truncated:
        issues.append(f"生成被截斷（stop=max_tokens）在第 {truncated} 步")
    if contexts and len(contexts) >= 2 and contexts[-1] > contexts[0] * 5:
        issues.append(f"context 從 {contexts[0]:,} 成長到 {contexts[-1]:,}")

    stats = {"steps": len(records), "calls": sum(calls.values()), "errors": sum(errors.values()),
             "first_context": contexts[0] if contexts else 0,
             "last_context": contexts[-1] if contexts else 0}
    return issues, stats


def main() -> int:
    parser = argparse.ArgumentParser(description="trace 分析")
    parser.add_argument("path", nargs="?", default="../layer3_agent/trace.jsonl")
    parser.add_argument("--check", action="store_true", help="有問題就回傳 1")
    args = parser.parse_args()

    path = Path(args.path)
    records = load(path)
    issues, stats = analyze(records)

    print(f"trace: {path}")
    print(f"{'step':>4}  {'stop':11s} {'calls':22s} {'ms':>8}  {'context':>9}  errors")
    print("-" * 74)
    for record in records:
        calls = ", ".join(c["name"] for c in record.get("calls", [])) or "-"
        ms = ", ".join(str(c.get("ms")) for c in record.get("calls", [])) or "-"
        errs = sum(1 for c in record.get("calls", []) if str(c.get("result", "")).startswith(("ERROR", "DENIED")))
        print(f"{record.get('step', 0):>4}  {str(record.get('stop')):11s} {calls:22s} {ms:>8}  "
              f"{record.get('messages_chars', 0):>9,}  {errs}")

    print("-" * 74)
    print(f"步數 {stats['steps']}   工具呼叫 {stats['calls']}   錯誤 observation {stats['errors']}")
    if stats["first_context"]:
        ratio = stats["last_context"] / max(stats["first_context"], 1)
        print(f"context: {stats['first_context']:,} → {stats['last_context']:,} ({ratio:.1f}x)")

    print("\n檢查：")
    if issues:
        for issue in issues:
            print(f"  ! {issue}")
    else:
        print("  沒有發現重複呼叫、重複錯誤或截斷")
    return 1 if (issues and args.check) else 0


if __name__ == "__main__":
    raise SystemExit(main())
