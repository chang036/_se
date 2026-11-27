#!/usr/bin/env python3
"""Layer 2 — Tool use。

到這裡為止，模型只會「說話」。這一層開始，它可以「要求做事」：
你給它工具清單 → 它回一個 tool_use → 你執行 → 把結果塞回去 → 它才回答。

跑法：
    python main.py --mock                              # 不連網（工具是真的執行）
    python main.py --mock --raw                        # 看參數碎片怎麼拼
    python main.py "現在幾點？順便算 1234 * 5678"        # 真的打 API
"""
from __future__ import annotations

import argparse
import ast
import codecs
import datetime as dt
import http.client
import json
import operator
import os
import sys
import time
from urllib.parse import urlparse

if os.name == "nt" and sys.stdout.isatty():
    try:
        import ctypes

        ctypes.windll.kernel32.SetConsoleOutputCP(65001)
    except Exception:
        pass

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

DEFAULTS = {
    "openai": {
        "base_url": "https://api.openai.com/v1",
        "path": "/chat/completions",
        "model": "gpt-4o-mini",
    },
    "anthropic": {
        "base_url": "https://api.anthropic.com",
        "path": "/v1/messages",
        "model": "claude-sonnet-4-5",
    },
}

# ==========================================================================
# 1. 工具：schema 給模型看，函式給自己跑
# ==========================================================================
OFFSETS = {"UTC": 0, "Asia/Taipei": 8, "Asia/Tokyo": 9, "Europe/London": 0}


def tool_now(timezone: str = "Asia/Taipei") -> str:
    if timezone not in OFFSETS:
        # 工具「失敗」不是程式 crash，是要回給模型看的一段文字
        raise ValueError(f"不支援的時區 {timezone!r}，可用：{', '.join(OFFSETS)}")
    tz = dt.timezone(dt.timedelta(hours=OFFSETS[timezone]))
    return dt.datetime.now(tz).strftime("%Y-%m-%d %H:%M:%S ") + timezone


_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}


def _eval_node(node):
    if isinstance(node, ast.Expression):
        return _eval_node(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
        left, right = _eval_node(node.left), _eval_node(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > 100:
            raise ValueError("指數太大")
        return _BIN_OPS[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        value = _eval_node(node.operand)
        return -value if isinstance(node.op, ast.USub) else value
    raise ValueError("只接受數字與 + - * / % **，不要傳程式碼給我")


def tool_calc(expression: str) -> str:
    # 模型給的參數是「不可信輸入」。這裡不用 eval，就是因為它不可信。
    value = _eval_node(ast.parse(expression, mode="eval"))
    return f"{expression} = {value}"


TOOLS = {
    "now": {
        "description": "取得現在時間。需要使用者問到『現在幾點』或日期時使用。",
        "parameters": {
            "type": "object",
            "properties": {
                "timezone": {
                    "type": "string",
                    "enum": list(OFFSETS),
                    "description": "時區，預設 Asia/Taipei",
                }
            },
            "required": [],
        },
        "run": tool_now,
    },
    "calc": {
        "description": "計算一個四則運算或次方運算式。只用於數學計算。",
        "parameters": {
            "type": "object",
            "properties": {
                "expression": {"type": "string", "description": "例如 1234 * 5678"},
            },
            "required": ["expression"],
        },
        "run": tool_calc,
    },
}


def tool_schemas(provider: str) -> list[dict]:
    if provider == "anthropic":
        return [
            {"name": name, "description": spec["description"], "input_schema": spec["parameters"]}
            for name, spec in TOOLS.items()
        ]
    return [
        {
            "type": "function",
            "function": {"name": name, "description": spec["description"], "parameters": spec["parameters"]},
        }
        for name, spec in TOOLS.items()
    ]


def execute_tool(name: str, raw_args: str) -> str:
    """回傳「要給模型看的一句話」。任何錯誤都變成 observation，不是例外。"""
    spec = TOOLS.get(name)
    if spec is None:
        return f"ERROR: 沒有叫 {name!r} 的工具。可用：{', '.join(TOOLS)}"
    try:
        args = json.loads(raw_args) if raw_args.strip() else {}
    except json.JSONDecodeError as error:
        return f"ERROR: 參數不是合法 JSON（{error}）。你送的是：{raw_args!r}"
    if not isinstance(args, dict):
        return f"ERROR: 參數必須是物件，收到 {type(args).__name__}"
    try:
        return str(spec["run"](**args))
    except TypeError as error:
        return f"ERROR: 參數不符合 schema（{error}）"
    except Exception as error:  # noqa: BLE001 — 工具的任何失敗都要能被模型看見
        return f"ERROR: {type(error).__name__}: {error}"


# ==========================================================================
# 2. 請求
# ==========================================================================
def build_body(provider, model, messages, system, max_tokens):
    body = {"model": model, "max_tokens": max_tokens, "stream": True, "messages": messages}
    if provider == "anthropic":
        body["tools"] = tool_schemas(provider)
        if system:
            body["system"] = system
    else:
        body["tools"] = tool_schemas(provider)
        body["stream_options"] = {"include_usage": True}
    return body


def build_headers(provider, api_key):
    if provider == "anthropic":
        return {
            "content-type": "application/json",
            "accept": "text/event-stream",
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
        }
    return {
        "content-type": "application/json",
        "accept": "text/event-stream",
        "authorization": f"Bearer {api_key}",
    }


# ==========================================================================
# 3. 傳輸（和 layer 1 一樣，複製過來讓這層能獨立跑）
# ==========================================================================
class SSEParser:
    def __init__(self):
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._buf = ""
        self._event = None
        self._data: list[str] = []

    def feed(self, chunk: bytes):
        self._buf += self._decoder.decode(chunk)
        events = []
        while True:
            idx = self._buf.find("\n")
            if idx == -1:
                break
            line, self._buf = self._buf[:idx], self._buf[idx + 1 :]
            if line.endswith("\r"):
                line = line[:-1]
            if line == "":
                if self._data:
                    events.append((self._event or "message", "\n".join(self._data)))
                self._event, self._data = None, []
            elif line.startswith(":"):
                continue
            elif ":" in line:
                field, _, value = line.partition(":")
                if value.startswith(" "):
                    value = value[1:]
                if field == "event":
                    self._event = value
                elif field == "data":
                    self._data.append(value)
        return events


def http_chunks(url, headers, payload, read_size=64):
    parts = urlparse(url)
    conn = http.client.HTTPSConnection(parts.hostname, parts.port, timeout=60)
    path = parts.path + (f"?{parts.query}" if parts.query else "")
    try:
        conn.request("POST", path, body=payload, headers=headers)
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError(f"HTTP {response.status}: {response.read().decode('utf-8', 'replace')}")
        while True:
            chunk = response.read1(read_size)
            if not chunk:
                break
            yield chunk
    finally:
        conn.close()


def mock_chunks(provider: str, frames: list[str], delay: float):
    raw = "".join(frames).encode("utf-8")
    sizes = [1, 2, 5, 3, 9, 1, 13, 4, 7, 2, 11, 64, 17, 128, 32, 256]
    offset = i = 0
    while offset < len(raw):
        size = sizes[i % len(sizes)]
        yield raw[offset : offset + size]
        offset += size
        i += 1
        if delay:
            time.sleep(delay)


# ==========================================================================
# 4. 收集：文字 + 工具呼叫（參數是碎片，要自己拼）
# ==========================================================================
class Turn:
    def __init__(self):
        self.text: list[str] = []
        self.tools: dict[int, dict] = {}  # index -> {id, name, args_text, fragments}
        self.stop = None
        self.usage: dict = {}

    def tool_list(self):
        return [self.tools[i] for i in sorted(self.tools)]


def absorb(provider: str, event: str, data: str, turn: Turn, raw: bool) -> None:
    if data == "[DONE]":
        return
    try:
        obj = json.loads(data)
    except json.JSONDecodeError:
        return

    if provider == "anthropic":
        kind = obj.get("type")
        if kind == "message_start":
            turn.usage.update((obj.get("message") or {}).get("usage") or {})
        elif kind == "content_block_start":
            block = obj.get("content_block") or {}
            if block.get("type") == "tool_use":
                index = obj.get("index", 0)
                turn.tools[index] = {
                    "id": block.get("id"),
                    "name": block.get("name"),
                    "args_text": "",
                    "fragments": [],
                }
        elif kind == "content_block_delta":
            delta = obj.get("delta") or {}
            if delta.get("type") == "text_delta":
                piece = delta.get("text") or ""
                turn.text.append(piece)
                print(piece, end="", flush=True)
            elif delta.get("type") == "input_json_delta":
                index = obj.get("index", 0)
                fragment = delta.get("partial_json") or ""
                slot = turn.tools.setdefault(index, {"id": None, "name": None, "args_text": "", "fragments": []})
                slot["args_text"] += fragment
                slot["fragments"].append(fragment)
                if raw:
                    print(f"\n    [參數碎片 {len(slot['fragments']):02d}] {fragment!r}", flush=True)
        elif kind == "message_delta":
            turn.stop = (obj.get("delta") or {}).get("stop_reason")
            turn.usage.update(obj.get("usage") or {})
        return

    for choice in obj.get("choices") or []:
        delta = choice.get("delta") or {}
        if delta.get("content"):
            turn.text.append(delta["content"])
            print(delta["content"], end="", flush=True)
        for call in delta.get("tool_calls") or []:
            index = call.get("index", 0)
            slot = turn.tools.setdefault(index, {"id": None, "name": None, "args_text": "", "fragments": []})
            if call.get("id"):
                slot["id"] = call["id"]
            fn = call.get("function") or {}
            if fn.get("name"):
                slot["name"] = fn["name"]
            if fn.get("arguments"):
                slot["args_text"] += fn["arguments"]
                slot["fragments"].append(fn["arguments"])
                if raw:
                    print(f"\n    [參數碎片 {len(slot['fragments']):02d}] {fn['arguments']!r}", flush=True)
        if choice.get("finish_reason"):
            turn.stop = choice["finish_reason"]
    if obj.get("usage"):
        turn.usage.update(obj["usage"])


def collect(provider, chunks, raw) -> Turn:
    parser = SSEParser()
    turn = Turn()
    for chunk in chunks:
        for event, data in parser.feed(chunk):
            absorb(provider, event, data, turn, raw)
    return turn


# ==========================================================================
# 5. 假模型（工具是真的執行，只有「模型」是假的）
# ==========================================================================
def _sse(event: str, obj: dict) -> str:
    head = f"event: {event}\n" if event else ""
    return head + "data: " + json.dumps(obj, ensure_ascii=False) + "\n\n"


def mock_turn1(provider: str, model: str) -> list[str]:
    if provider == "anthropic":
        return [
            _sse("message_start", {
                "type": "message_start",
                "message": {"id": "msg_mock", "type": "message", "role": "assistant", "model": model,
                            "content": [], "usage": {"input_tokens": 88, "output_tokens": 1}},
            }),
            _sse("content_block_start", {"type": "content_block_start", "index": 0,
                                         "content_block": {"type": "text", "text": ""}}),
            _sse("content_block_delta", {"type": "content_block_delta", "index": 0,
                                         "delta": {"type": "text_delta", "text": "我查一下現在時間。"}}),
            _sse("content_block_stop", {"type": "content_block_stop", "index": 0}),
            _sse("content_block_start", {"type": "content_block_start", "index": 1,
                                         "content_block": {"type": "tool_use", "id": "toolu_mock_1",
                                                           "name": "now", "input": {}}}),
            _sse("content_block_delta", {"type": "content_block_delta", "index": 1,
                                         "delta": {"type": "input_json_delta", "partial_json": '{"time'}}),
            _sse("content_block_delta", {"type": "content_block_delta", "index": 1,
                                         "delta": {"type": "input_json_delta", "partial_json": 'zone": "Asia/Taipei"}'}}),
            _sse("content_block_stop", {"type": "content_block_stop", "index": 1}),
            _sse("message_delta", {"type": "message_delta", "delta": {"stop_reason": "tool_use"},
                                   "usage": {"output_tokens": 42}}),
            _sse("message_stop", {"type": "message_stop"}),
        ]

    base = {"id": "chatcmpl-mock", "object": "chat.completion.chunk", "model": model}
    return [
        _sse("", {**base, "choices": [{"index": 0, "delta": {"role": "assistant", "content": "我查一下現在時間。"},
                                       "finish_reason": None}]}),
        _sse("", {**base, "choices": [{"index": 0, "delta": {"tool_calls": [
            {"index": 0, "id": "call_mock_1", "type": "function",
             "function": {"name": "now", "arguments": ""}}]}, "finish_reason": None}]}),
        _sse("", {**base, "choices": [{"index": 0, "delta": {"tool_calls": [
            {"index": 0, "function": {"arguments": '{"time'}}]}, "finish_reason": None}]}),
        _sse("", {**base, "choices": [{"index": 0, "delta": {"tool_calls": [
            {"index": 0, "function": {"arguments": 'zone": "Asia/Taipei"}'}}]}, "finish_reason": None}]}),
        _sse("", {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]}),
        _sse("", {**base, "choices": [], "usage": {"prompt_tokens": 88, "completion_tokens": 42, "total_tokens": 130}}),
        "data: [DONE]\n\n",
    ]


def mock_turn2(provider: str, model: str, result: str) -> list[str]:
    sentence = f"工具回傳：{result}。所以現在就是這個時間。"
    if provider == "anthropic":
        return [
            _sse("message_start", {"type": "message_start", "message": {
                "id": "msg_mock2", "type": "message", "role": "assistant", "model": model,
                "content": [], "usage": {"input_tokens": 140, "output_tokens": 1}}}),
            _sse("content_block_start", {"type": "content_block_start", "index": 0,
                                         "content_block": {"type": "text", "text": ""}}),
            *[_sse("content_block_delta", {"type": "content_block_delta", "index": 0,
                                           "delta": {"type": "text_delta", "text": ch}}) for ch in sentence],
            _sse("content_block_stop", {"type": "content_block_stop", "index": 0}),
            _sse("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn"},
                                   "usage": {"output_tokens": len(sentence)}}),
            _sse("message_stop", {"type": "message_stop"}),
        ]

    base = {"id": "chatcmpl-mock2", "object": "chat.completion.chunk", "model": model}
    frames = [_sse("", {**base, "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""},
                                             "finish_reason": None}]})]
    frames += [_sse("", {**base, "choices": [{"index": 0, "delta": {"content": ch}, "finish_reason": None}]})
               for ch in sentence]
    frames += [
        _sse("", {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}),
        _sse("", {**base, "choices": [], "usage": {"prompt_tokens": 140, "completion_tokens": len(sentence),
                                                   "total_tokens": 140 + len(sentence)}}),
        "data: [DONE]\n\n",
    ]
    return frames


# ==========================================================================
# 6. 主流程：一輪 tool use（layer 3 才會變成 while 迴圈）
# ==========================================================================
def main() -> int:
    parser = argparse.ArgumentParser(description="Layer 2: tool use")
    parser.add_argument("prompt", nargs="?", default="現在幾點？")
    parser.add_argument("--system", default=None)
    parser.add_argument("--max-tokens", type=int, default=512)
    parser.add_argument("--mock", action="store_true")
    parser.add_argument("--raw", action="store_true", help="印出參數碎片")
    parser.add_argument("--show-body", action="store_true", help="印出每一輪的完整 request body")
    parser.add_argument("--delay", type=float, default=0.004)
    args = parser.parse_args()

    provider = os.environ.get("LLM_PROVIDER", "openai").strip().lower()
    if provider not in DEFAULTS:
        print(f"LLM_PROVIDER 只接受 {list(DEFAULTS)}")
        return 2
    cfg = DEFAULTS[provider]
    base_url = (os.environ.get("LLM_BASE_URL") or cfg["base_url"]).rstrip("/")
    model = os.environ.get("LLM_MODEL") or cfg["model"]
    api_key = os.environ.get("LLM_API_KEY", "").strip()
    url = base_url if base_url.endswith(cfg["path"]) else base_url + cfg["path"]
    headers = build_headers(provider, api_key)

    if not args.mock and not api_key:
        print("LLM_API_KEY 沒有設定。先跑 --mock。")
        return 2

    messages: list[dict] = [{"role": "user", "content": args.prompt}]

    def run_turn(chunks, label: str) -> Turn:
        print(f"\n[{label}] ", end="", flush=True)
        turn = collect(provider, chunks, args.raw)
        print()
        if turn.stop:
            print(f"[{label}] stop_reason = {turn.stop}")
        return turn

    def emit_body(body: dict, label: str) -> None:
        if args.show_body:
            print(f"\n--- request body（{label}）---")
            print(json.dumps(body, ensure_ascii=False, indent=2))

    def post(body: dict):
        return http_chunks(url, headers, json.dumps(body, ensure_ascii=False).encode("utf-8"))

    print(f"工具：{', '.join(TOOLS)}")
    print(f"使用者：{args.prompt}")
    if args.mock:
        print("(mock：模型是假的，工具是真的會執行)")

    # ---- 第 1 輪：模型決定要不要用工具 ----
    body1 = build_body(provider, model, messages, args.system, args.max_tokens)
    emit_body(body1, "第 1 輪")
    if args.mock:
        chunks1 = mock_chunks(provider, mock_turn1(provider, model), args.delay)
    else:
        chunks1 = post(body1)
    turn1 = run_turn(chunks1, "round 1")

    if not turn1.tools:
        print("\n模型沒有要求用工具，直接回答完了。")
        print("（把 prompt 改成「現在幾點」再試一次）")
        return 0

    # ---- 執行工具：這裡是整層的重點 ----
    calls = turn1.tool_list()
    print(f"\n[執行] 模型要求呼叫 {len(calls)} 個工具")
    results: dict[str, str] = {}
    for call in calls:
        raw_args = call["args_text"] or "{}"
        print(f"  - {call['name']}({raw_args})")
        try:
            json.loads(raw_args)
        except json.JSONDecodeError:
            print("    ↑ 參數不是合法 JSON。模型吐壞了，但我們還是把錯誤回給它。")
        result = execute_tool(call["name"], raw_args)
        results[call["id"]] = result
        print(f"    → {result}")

    # ---- 把工具結果塞回 messages：兩個 provider 的形狀完全不同 ----
    if provider == "anthropic":
        assistant_content = []
        if turn1.text:
            assistant_content.append({"type": "text", "text": "".join(turn1.text)})
        for call in calls:
            assistant_content.append({
                "type": "tool_use", "id": call["id"], "name": call["name"],
                "input": json.loads(call["args_text"] or "{}"),
            })
        messages.append({"role": "assistant", "content": assistant_content})
        messages.append({"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": call["id"], "content": results[call["id"]]}
            for call in calls
        ]})
    else:
        messages.append({
            "role": "assistant",
            "content": "".join(turn1.text) or None,
            "tool_calls": [
                {"id": call["id"], "type": "function",
                 "function": {"name": call["name"], "arguments": call["args_text"] or "{}"}}
                for call in calls
            ],
        })
        for call in calls:
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": results[call["id"]]})

    # ---- 第 2 輪：模型看到工具結果，才回答使用者 ----
    body2 = build_body(provider, model, messages, args.system, args.max_tokens)
    emit_body(body2, "第 2 輪")
    if args.mock:
        first = calls[0]
        chunks2 = mock_chunks(provider, mock_turn2(provider, model, results[first["id"]]), args.delay)
    else:
        chunks2 = post(body2)
    turn2 = run_turn(chunks2, "round 2")

    print("\n" + "-" * 62)
    print(f"最終回答：{''.join(turn2.text)}")
    print(f"stop_reason：{turn2.stop}")
    print("-" * 62)
    print("模型沒有『執行』任何東西。它只是輸出了一段 JSON，說『請幫我呼叫 now』。")
    print("真正跑函式的是你。這就是 agent 和 chatbot 的分界線。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
