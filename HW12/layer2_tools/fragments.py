#!/usr/bin/env python3
"""Layer 2 附餐 — 串流時，tool 的參數是一堆碎片。

非串流時，tool_use 的 input 是一個完整 JSON，看起來很乾淨。
串流時，它是這樣來的：

    {"type":"input_json_delta","partial_json":"{\"pa"}
    {"type":"input_json_delta","partial_json":"th\": \"not"}
    {"type":"input_json_delta","partial_json":"es.txt\"}"}

三件事要記住：
  1. 碎片可能切在任何地方，包含跳脫字元中間（"\\" 和 "n" 被切開）。
  2. 所以只能「字串串接」，不能逐段 json.loads，也不能逐段 decode escape。
  3. 收到 content_block_stop 才能 parse。parse 完還是要驗證（模型可能吐錯型別）。

跑法：
    python fragments.py            # 看碎片怎麼拼回完整參數
    python fragments.py --broken   # 故意每段都 parse，看它怎麼爆
"""
from __future__ import annotations

import json
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# 真實的 Anthropic 串流長相（節錄，id 與內容是假的）
FRAMES = [
    ("content_block_start", {"type": "content_block_start", "index": 0,
                             "content_block": {"type": "tool_use", "id": "toolu_01", "name": "read_file", "input": {}}}),
    ("content_block_delta", {"type": "content_block_delta", "index": 0,
                             "delta": {"type": "input_json_delta", "partial_json": '{"pa'}}),
    ("content_block_delta", {"type": "content_block_delta", "index": 0,
                             "delta": {"type": "input_json_delta", "partial_json": 'th": "not'}}),
    ("content_block_delta", {"type": "content_block_delta", "index": 0,
                             "delta": {"type": "input_json_delta", "partial_json": 'es.txt"}'}}),
    ("content_block_stop", {"type": "content_block_stop", "index": 0}),
]

# 這一段故意切在跳脫字元中間：值裡的 \" 被拆成「a\」和「"b」兩段
ESCAPE_FRAMES = [
    '{"type":"input_json_delta","partial_json":"{\\"path\\": \\"a\\\\"}',
    '{"type":"input_json_delta","partial_json":"\\"b\\"}"}',
]


def main() -> int:
    broken = "--broken" in sys.argv

    print("=" * 62)
    print("1. Anthropic：input_json_delta 的碎片")
    print("=" * 62)

    name, raw = None, ""
    for i, (kind, payload) in enumerate(FRAMES, 1):
        if kind == "content_block_start":
            name = payload["content_block"]["name"]
            print(f"[{i}] {kind:22s} name={name}  input={payload['content_block']['input']}")
            continue
        if kind == "content_block_stop":
            print(f"[{i}] {kind:22s} ← 到這裡才可以 parse")
            continue

        fragment = payload["delta"]["partial_json"]
        print(f"[{i}] {kind:22s} +{fragment!r}")
        raw += fragment

        if broken:
            try:
                json.loads(fragment)
                print("     ↑ 居然 parse 成功？（這只是巧合，下一段就會爆）")
            except json.JSONDecodeError as error:
                print(f"     ↑ JSONDecodeError: {error.msg}（位置 {error.pos}）")

    print(f"\n拼起來的字串：{raw!r}")
    arguments = json.loads(raw)
    print(f"parse 後      ：{arguments}")
    print(f"可以呼叫了    ：{name}(**{arguments})")

    print()
    print("=" * 62)
    print("2. 為什麼不能逐段處理：跳脫字元會被切開")
    print("=" * 62)
    joined = ""
    for i, fragment in enumerate(ESCAPE_FRAMES, 1):
        print(f"[{i}] {fragment}")
        joined += fragment
    # 這裡的 fragment 本身是 JSON 事件，示範的是「事件裡的 partial_json 欄位」
    partials = [json.loads(f)["partial_json"] for f in ESCAPE_FRAMES]
    print(f"\npartial_json 依序：{partials}")
    print(f"串接後            ：{''.join(partials)!r}")
    print(f"parse 後          ：{json.loads(''.join(partials))}")
    print("\n第一段結尾是 a\\，第二段開頭是 \"b。如果你在中間 decode escape，會得到錯的字串。")
    print("規則：串流時只做「字串相加」，parse 留到最後一次。")

    print()
    print("=" * 62)
    print("3. OpenAI：同一件事，不同欄位名")
    print("=" * 62)
    print('delta.tool_calls[0].function.arguments 也是碎片，一樣要累積：')
    for fragment in ['{"pa', 'th": "not', 'es.txt"}']:
        print(f"  + {fragment!r}")
    print(f"  = {json.loads('{\"path\": \"notes.txt\"}')}")

    print()
    print('備註：parse 成功不代表參數正確。模型可能給你 {"path": 123}，')
    print("      所以 parse 之後還是要驗證型別與必填欄位，才能餵給真的函式。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
