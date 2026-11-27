#!/usr/bin/env python3
"""沙箱的測試 —— 不需要模型、不需要網路。

工具的 bug 和模型的 bug 要分開測。這裡測的是「工具會不會被騙」。
跑法：
    python test_sandbox.py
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
    print(f"{'ok  ' if ok else 'FAIL'} {label}\n     → {got[:120]}")


check("列出檔案", lambda: main.execute_tool("list_files", "{}"), "notes.txt")
check("讀得到檔案", lambda: main.execute_tool("read_file", '{"path": "notes.txt"}'), "8443")
check("讀得到另一個檔案", lambda: main.execute_tool("read_file", '{"path": "changelog.md"}'), "10.0.7.42")

# 下面這幾個才是重點：模型（或 prompt injection）會試著讀不該讀的東西
check("擋掉 .. 逃逸", lambda: main.execute_tool("read_file", '{"path": "../../main.py"}'), "PermissionError")
check("擋掉絕對路徑", lambda: main.execute_tool("read_file", '{"path": "C:/Windows/win.ini"}'), "PermissionError")
check("擋掉 sandbox 本身", lambda: main.execute_tool("read_file", '{"path": "."}'), "ERROR")

check("檔名錯會列出可用檔案", lambda: main.execute_tool("read_file", '{"path": "note.txt"}'), "notes.txt")
check("不存在的工具", lambda: main.execute_tool("rm_rf", "{}"), "ERROR")

# 重複偵測靠這個：同一個呼叫、參數順序不同，要算同一次
check("參數正規化", lambda: main.canonical_args('{"b": 1, "a": 2}'), '{"a": 2, "b": 1}')

passed = sum(results)
print(f"\n{passed}/{len(results)} passed")
raise SystemExit(0 if passed == len(results) else 1)
