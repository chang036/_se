#!/usr/bin/env python3
"""Layer 3 — Agent loop。

Layer 2 是「一輪」：問 → 工具 → 答。
Layer 3 把它包進 while：只要 stop_reason 說「我還要做事」，就再跑一輪。

同時加上三個「停下來」的機制，因為會跑的迴圈不等于好用的 agent：
  1. max_steps      硬上限
  2. repeat_guard   同一個呼叫重複 3 次就停（模型卡住）
  3. token_budget   累積 token 超過預算就停（錢包上限）

跑法：
    python main.py --mock                       # 兩步完成：讀檔 → 回答
    python main.py --mock --scenario retry      # 讀錯檔 → 看錯誤 → 換檔名
    python main.py --mock --scenario stuck      # 卡住 → 重複偵測出手
    python main.py "筆記裡的 port 是多少？"        # 真的打 API
"""
from __future__ import annotations

import argparse
import codecs
import http.client
import json
import os
import re
import sys
import time
from collections import Counter
from pathlib import Path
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

SANDBOX = (Path(__file__).parent / "sandbox").resolve()
MAX_FILE_CHARS = 4000

# ==========================================================================
# 1. 工具（有沙箱，因為這次真的會碰檔案系統）
# ==========================================================================
def _safe_path(relative: str) -> Path:
    if not relative or os.path.isabs(relative):
        raise PermissionError(f"只接受 sandbox 內的相對路徑，收到 {relative!r}")
    candidate = (SANDBOX / relative).resolve()
    if candidate != SANDBOX and SANDBOX not in candidate.parents:
        raise PermissionError(f"路徑逃出 sandbox：{relative!r}")
    return candidate


def tool_list_files() -> str:
    names = sorted(p.name for p in SANDBOX.iterdir() if p.is_file())
    return "\n".join(names) if names else "(sandbox 是空的)"


def tool_read_file(path: str) -> str:
    target = _safe_path(path)
    if not target.exists():
        raise FileNotFoundError(f"找不到 {path!r}。sandbox 裡有：{', '.join(p.name for p in SANDBOX.iterdir())}")
    if not target.is_file():
        raise IsADirectoryError(f"{path!r} 是資料夾，不是檔案")
    text = target.read_text(encoding="utf-8", errors="replace")
    if len(text) > MAX_FILE_CHARS:
        return text[:MAX_FILE_CHARS] + f"\n...(已截斷，原檔 {len(text)} 字元)"
    return text


TOOLS = {
    "list_files": {
        "description": "列出 sandbox 裡有哪些檔案。不確定檔名時先用這個。",
        "parameters": {"type": "object", "properties": {}, "required": []},
        "run": tool_list_files,
    },
    "read_file": {
        "description": "讀取 sandbox 內的文字檔。path 是相對路徑，例如 notes.txt。",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "相對 sandbox 的檔案路徑"}},
            "required": ["path"],
        },
        "run": tool_read_file,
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
    spec = TOOLS.get(name)
    if spec is None:
        return f"ERROR: 沒有叫 {name!r} 的工具。可用：{', '.join(TOOLS)}"
    try:
        args = json.loads(raw_args) if raw_args.strip() else {}
    except json.JSONDecodeError as error:
        return f"ERROR: 參數不是合法 JSON（{error}）。你送的是：{raw_args!r}"
    if not isinstance(args, dict):
        return "ERROR: 參數必須是物件"
    try:
        return str(spec["run"](**args))
    except TypeError as error:
        return f"ERROR: 參數不符合 schema（{error}）"
    except Exception as error:  # noqa: BLE001
        return f"ERROR: {type(error).__name__}: {error}"


# ==========================================================================
# 2. 請求
# ==========================================================================
def build_body(provider, model, messages, system, max_tokens):
    body = {"model": model, "max_tokens": max_tokens, "stream": True, "messages": messages,
            "tools": tool_schemas(provider)}
    if provider == "anthropic":
        if system:
            body["system"] = system
    else:
        body["stream_options"] = {"include_usage": True}
    return body


def build_headers(provider, api_key):
    if provider == "anthropic":
        return {"content-type": "application/json", "accept": "text/event-stream",
                "x-api-key": api_key, "anthropic-version": "2023-06-01"}
    return {"content-type": "application/json", "accept": "text/event-stream",
            "authorization": f"Bearer {api_key}"}


# ==========================================================================
# 3. 傳輸（同 layer 1/2）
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


def mock_chunks(frames: list[str], delay: float):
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
# 4. 收集
# ==========================================================================
class Turn:
    def __init__(self):
        self.text: list[str] = []
        self.tools: dict[int, dict] = {}
        self.stop = None
        self.usage: dict = {}

    def tool_list(self):
        return [self.tools[i] for i in sorted(self.tools)]


def absorb(provider: str, event: str, data: str, turn: Turn) -> None:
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
                turn.tools[obj.get("index", 0)] = {
                    "id": block.get("id"), "name": block.get("name"), "args_text": "", "input": block.get("input"),
                }
        elif kind == "content_block_delta":
            delta = obj.get("delta") or {}
            if delta.get("type") == "text_delta":
                piece = delta.get("text") or ""
                turn.text.append(piece)
                print(piece, end="", flush=True)
            elif delta.get("type") == "input_json_delta":
                slot = turn.tools.setdefault(obj.get("index", 0),
                                             {"id": None, "name": None, "args_text": "", "input": None})
                slot["args_text"] += delta.get("partial_json") or ""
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
            slot = turn.tools.setdefault(call.get("index", 0),
                                         {"id": None, "name": None, "args_text": "", "input": None})
            if call.get("id"):
                slot["id"] = call["id"]
            fn = call.get("function") or {}
            if fn.get("name"):
                slot["name"] = fn["name"]
            if fn.get("arguments"):
                slot["args_text"] += fn["arguments"]
        if choice.get("finish_reason"):
            turn.stop = choice["finish_reason"]
    if obj.get("usage"):
        turn.usage.update(obj["usage"])


def collect(provider, chunks) -> Turn:
    parser = SSEParser()
    turn = Turn()
    for chunk in chunks:
        for event, data in parser.feed(chunk):
            absorb(provider, event, data, turn)
    return turn


# ==========================================================================
# 5. 假模型：照劇本演，但工具是真的
# ==========================================================================
def _sse(event: str, obj: dict) -> str:
    head = f"event: {event}\n" if event else ""
    return head + "data: " + json.dumps(obj, ensure_ascii=False) + "\n\n"


def mock_frames(provider: str, model: str, text: str, calls: list[tuple[str, dict]]) -> list[str]:
    """把「一段文字 + 幾個工具呼叫」變成看起來像真的 SSE。"""
    if provider == "anthropic":
        frames = [_sse("message_start", {"type": "message_start", "message": {
            "id": "msg_mock", "type": "message", "role": "assistant", "model": model,
            "content": [], "usage": {"input_tokens": 210, "output_tokens": 1}}})]
        index = 0
        if text:
            frames += [
                _sse("content_block_start", {"type": "content_block_start", "index": index,
                                             "content_block": {"type": "text", "text": ""}}),
                *[_sse("content_block_delta", {"type": "content_block_delta", "index": index,
                                               "delta": {"type": "text_delta", "text": ch}}) for ch in text],
                _sse("content_block_stop", {"type": "content_block_stop", "index": index}),
            ]
            index += 1
        for i, (name, args) in enumerate(calls):
            payload = json.dumps(args, ensure_ascii=False)
            half = max(1, len(payload) // 2)
            frames += [
                _sse("content_block_start", {"type": "content_block_start", "index": index,
                                             "content_block": {"type": "tool_use", "id": f"toolu_mock_{i}",
                                                               "name": name, "input": {}}}),
                _sse("content_block_delta", {"type": "content_block_delta", "index": index,
                                             "delta": {"type": "input_json_delta", "partial_json": payload[:half]}}),
                _sse("content_block_delta", {"type": "content_block_delta", "index": index,
                                             "delta": {"type": "input_json_delta", "partial_json": payload[half:]}}),
                _sse("content_block_stop", {"type": "content_block_stop", "index": index}),
            ]
            index += 1
        frames += [
            _sse("message_delta", {"type": "message_delta",
                                   "delta": {"stop_reason": "tool_use" if calls else "end_turn"},
                                   "usage": {"output_tokens": 30}}),
            _sse("message_stop", {"type": "message_stop"}),
        ]
        return frames

    base = {"id": "chatcmpl-mock", "object": "chat.completion.chunk", "model": model}
    frames = [_sse("", {**base, "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""},
                                             "finish_reason": None}]})]
    frames += [_sse("", {**base, "choices": [{"index": 0, "delta": {"content": ch}, "finish_reason": None}]})
               for ch in text]
    for i, (name, args) in enumerate(calls):
        payload = json.dumps(args, ensure_ascii=False)
        half = max(1, len(payload) // 2)
        frames += [
            _sse("", {**base, "choices": [{"index": 0, "delta": {"tool_calls": [
                {"index": i, "id": f"call_mock_{i}", "type": "function",
                 "function": {"name": name, "arguments": ""}}]}, "finish_reason": None}]}),
            _sse("", {**base, "choices": [{"index": 0, "delta": {"tool_calls": [
                {"index": i, "function": {"arguments": payload[:half]}}]}, "finish_reason": None}]}),
            _sse("", {**base, "choices": [{"index": 0, "delta": {"tool_calls": [
                {"index": i, "function": {"arguments": payload[half:]}}]}, "finish_reason": None}]}),
        ]
    frames += [
        _sse("", {**base, "choices": [{"index": 0, "delta": {},
                                       "finish_reason": "tool_calls" if calls else "stop"}]}),
        _sse("", {**base, "choices": [], "usage": {"prompt_tokens": 210, "completion_tokens": 30,
                                                   "total_tokens": 240}}),
        "data: [DONE]\n\n",
    ]
    return frames


def mock_next(scenario: str, step: int, results: list[str]) -> dict:
    """劇本：決定這一步要說話、還是呼叫工具。"""
    if scenario == "retry":
        if step == 1:
            return {"text": "我先看看筆記。", "calls": [("read_file", {"path": "note.txt"})]}
        if step == 2:
            return {"text": "檔名不對，我改用清單上的名字。", "calls": [("read_file", {"path": "notes.txt"})]}
    if scenario == "stuck":
        return {"text": "", "calls": [("read_file", {"path": "notes.txt"})]}

    if step == 1:
        return {"text": "我看一下筆記。", "calls": [("read_file", {"path": "notes.txt"})]}

    content = next((r for r in reversed(results) if not r.startswith("ERROR")), "")
    match = re.search(r"port:\s*(\d+)", content)
    port = match.group(1) if match else "未知"
    return {"text": f"筆記裡寫的 port 是 {port}，而且待辦事項提到要等憑證下來才改成 443。", "calls": []}


# ==========================================================================
# 6. 主流程：while 迴圈 + 三個煞車
# ==========================================================================
def main() -> int:
    parser = argparse.ArgumentParser(description="Layer 3: agent loop")
    parser.add_argument("prompt", nargs="?", default="筆記裡的 port 是多少？")
    parser.add_argument("--system", default=None)
    parser.add_argument("--max-tokens", type=int, default=512)
    parser.add_argument("--max-steps", type=int, default=8)
    parser.add_argument("--budget", type=int, default=20000, help="累積 token 上限")
    parser.add_argument("--mock", action="store_true")
    parser.add_argument("--scenario", choices=["happy", "retry", "stuck"], default="happy")
    parser.add_argument("--show-body", action="store_true")
    parser.add_argument("--delay", type=float, default=0.001)
    parser.add_argument("--no-trace", action="store_true", help="不要寫 trace.jsonl")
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
    trace: list[dict] = []
    seen: Counter = Counter()
    total_tokens = 0
    reason = "max_steps"
    final_text = ""
    results: list[str] = []

    print(f"工具：{', '.join(TOOLS)}    sandbox：{SANDBOX}")
    print(f"使用者：{args.prompt}")
    print(f"上限：{args.max_steps} 步 / {args.budget} tokens")
    if args.mock:
        print(f"(mock：劇本 = {args.scenario}，工具是真的會跑)")

    for step in range(1, args.max_steps + 1):
        print(f"\n── step {step} " + "─" * 50)
        body = build_body(provider, model, messages, args.system, args.max_tokens)
        if args.show_body:
            print(json.dumps(body, ensure_ascii=False, indent=2))

        if args.mock:
            spec = mock_next(args.scenario, step, results)
            chunks = mock_chunks(mock_frames(provider, model, spec["text"], spec["calls"]), args.delay)
        else:
            chunks = http_chunks(url, headers, json.dumps(body, ensure_ascii=False).encode("utf-8"))

        turn = collect(provider, chunks)
        print()
        print(f"[stop_reason] {turn.stop}")
        messages.append(assistant_message(provider, turn))
        total_tokens += int(turn.usage.get("input_tokens") or turn.usage.get("prompt_tokens") or 0)
        total_tokens += int(turn.usage.get("output_tokens") or turn.usage.get("completion_tokens") or 0)

        calls = turn.tool_list()
        step_record = {"step": step, "stop": turn.stop, "text": "".join(turn.text),
                       "calls": [], "usage": turn.usage, "messages_chars": len(json.dumps(messages, ensure_ascii=False))}

        if not calls:
            final_text = "".join(turn.text)
            reason = "model_done"
            trace.append(step_record)
            break

        repeated = False
        for call in calls:
            name = call["name"]
            raw_args = call["args_text"] or "{}"
            key = (name, canonical_args(raw_args))
            seen[key] += 1
            print(f"[呼叫] {name}({raw_args})   第 {seen[key]} 次")
            if seen[key] >= 3:
                repeated = True
                print("       ↑ 同樣的呼叫第 3 次了。這是模型卡住的典型症狀。")
                break

            started = time.perf_counter()
            result = execute_tool(name, raw_args)
            elapsed = (time.perf_counter() - started) * 1000
            results.append(result)
            print(f"[結果] {shorten(result)}")
            step_record["calls"].append({"name": name, "args": raw_args, "result": result,
                                         "ms": round(elapsed, 1)})
            append_tool_result(provider, messages, call, result)

        trace.append(step_record)
        print(f"[context] messages 現在 {step_record['messages_chars']:,} 字元")

        if repeated:
            reason = "repeat_guard"
            final_text = "（agent 停下來了：同一個工具呼叫重複太多次，這通常代表模型卡住或工具一直失敗。）"
            break
        if total_tokens > args.budget:
            reason = "token_budget"
            final_text = f"（agent 停下來了：已用 {total_tokens} tokens，超過預算 {args.budget}。）"
            break

    if not args.no_trace:
        Path(__file__).with_name("trace.jsonl").write_text(
            "\n".join(json.dumps(record, ensure_ascii=False) for record in trace) + "\n", encoding="utf-8"
        )

    print("\n" + "=" * 62)
    print("結束原因：", {"model_done": "模型說完了", "max_steps": "撞到步數上限",
                        "repeat_guard": "重複呼叫偵測", "token_budget": "token 預算"}[reason])
    print(f"步數：{len(trace)}    累積 tokens：{total_tokens}")
    print(f"回答：{final_text}")
    print("=" * 62)
    for record in trace:
        tools = ", ".join(c["name"] for c in record["calls"]) or "-"
        print(f"  step {record['step']}: {str(record['stop']):10s} {tools:24s} {record['messages_chars']:,} 字元")
    if not args.no_trace:
        print("\n完整軌跡寫在 trace.jsonl —— 第 5 層的 eval 就是從這裡長出來的。")
    return 0


# ==========================================================================
# 7. 訊息組裝（兩個 provider 的形狀不同，集中在這裡）
# ==========================================================================
def assistant_message(provider: str, turn: Turn) -> dict:
    calls = turn.tool_list()
    text = "".join(turn.text)
    if provider == "anthropic":
        content = []
        if text:
            content.append({"type": "text", "text": text})
        for call in calls:
            content.append({"type": "tool_use", "id": call["id"], "name": call["name"],
                            "input": json.loads(call["args_text"] or "{}")})
        return {"role": "assistant", "content": content}
    return {"role": "assistant", "content": text or None,
            "tool_calls": [{"id": call["id"], "type": "function",
                            "function": {"name": call["name"], "arguments": call["args_text"] or "{}"}}
                           for call in calls]}


def append_tool_result(provider: str, messages: list[dict], call: dict, result: str) -> None:
    if provider == "anthropic":
        if messages and messages[-1]["role"] == "user" and isinstance(messages[-1]["content"], list) \
                and messages[-1]["content"] and messages[-1]["content"][0].get("type") == "tool_result":
            messages[-1]["content"].append({"type": "tool_result", "tool_use_id": call["id"], "content": result})
        else:
            messages.append({"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": call["id"], "content": result}]})
    else:
        messages.append({"role": "tool", "tool_call_id": call["id"], "content": result})


def canonical_args(raw: str) -> str:
    try:
        return json.dumps(json.loads(raw), sort_keys=True, ensure_ascii=False)
    except json.JSONDecodeError:
        return raw


def shorten(text: str, limit: int = 90) -> str:
    one_line = text.replace("\n", " ⏎ ")
    return one_line if len(one_line) <= limit else one_line[:limit] + "…"


if __name__ == "__main__":
    raise SystemExit(main())
