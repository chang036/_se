#!/usr/bin/env python3
"""工具的單元測試 —— 不需要模型、不需要網路、不需要金鑰。

為什麼要單獨測工具？
因為「模型選錯工具」和「工具本身有 bug」是兩種完全不同的錯。
混在一起測，你永遠不知道要修哪一邊。

跑法：
    python test_tools.py
"""
from __future__ import annotations

import main

results: list[bool] = []


def check(label: str, fn, expect: str) -> None:
    try:
        got = fn()
    except Exception as error:  # noqa: BLE001
        got = f"EXCEPTION {type(error).__name__}: {error}"
    ok = expect in got
    results.append(ok)
    print(f"{'ok  ' if ok else 'FAIL'} {label}\n     → {got}")


check("四則運算", lambda: main.execute_tool("calc", '{"expression": "1234 * 5678"}'), "= 7006652")
check("運算優先順序", lambda: main.execute_tool("calc", '{"expression": "2 + 3 * 4"}'), "= 14")
check("次方", lambda: main.execute_tool("calc", '{"expression": "2 ** 10"}'), "= 1024")

# 模型給的參數是不可信輸入：這裡如果回傳程式碼執行結果，就是災難
check("擋掉程式碼注入", lambda: main.execute_tool("calc", '{"expression": "__import__(\'os\').system(\'whoami\')"}'), "ERROR")
check("擋掉屬性存取", lambda: main.execute_tool("calc", '{"expression": "(1).__class__"}'), "ERROR")
check("擋掉過大指數", lambda: main.execute_tool("calc", '{"expression": "9 ** 99999"}'), "ERROR")

check("時區正確", lambda: main.execute_tool("now", '{"timezone": "UTC"}'), "UTC")
check("不支援的時區", lambda: main.execute_tool("now", '{"timezone": "Mars"}'), "ERROR")

check("不存在的工具", lambda: main.execute_tool("delete_everything", "{}"), "ERROR")
check("壞掉的 JSON", lambda: main.execute_tool("calc", '{"expression": "1 + 1"'), "ERROR")
check("參數型別錯誤", lambda: main.execute_tool("calc", "[]"), "ERROR")
check("少給必填參數", lambda: main.execute_tool("calc", "{}"), "ERROR")

passed = sum(results)
print(f"\n{passed}/{len(results)} passed")
raise SystemExit(0 if passed == len(results) else 1)
