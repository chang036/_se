#!/usr/bin/env python3
"""Layer 4 — Context 管理。

到 layer 3 為止，agent 的記憶策略是「全部都留著」。這一層要面對它的代價：
每一步都重送整包歷史，第 20 步的 input 是第 1 步的 20 倍，而且大部分是重複的。

四種策略，從最笨到最實用：
    none     什麼都不做，撞牆為止（看真正的錯誤長什麼樣）
    mask     把舊的工具結果換成一行摘要（保留結構，成本最低）
    drop     整組丟掉舊的對話（要按「回合」丟，不能按訊息丟）
    summary  把舊的換成一段結構化摘要（有損，但記得住方向）

跑法：
    python main.py --mock --strategy none        # 第 4 步爆掉
    python main.py --mock --strategy mask        # 活下來
    python main.py --mock --scenario grep        # 根本不需要管理：先搜再讀
    python main.py "big_log.txt 裡有幾個 ERROR？"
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
    "openai": {"base_url": "https://api.openai.com/v1", "path": "/chat/completions", "model": "gpt-4o-mini"},
    "anthropic": {"base_url": "https://api.anthropic.com", "path": "/v1/messages", "model": "claude-sonnet-4-5"},
}

SANDBOX = (Path(__file__).parent / "sandbox").resolve()
MAX_LINES = 1000


# ==========================================================================
# 1. token 估算：沒有 tokenizer 也能抓到數量級
# ==========================================================================
def estimate_tokens(text: str) -> int:
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    return int(cjk * 1.1 + (len(text) - cjk) / 4) + 1


def estimate_messages(messages: list[dict]) -> int:
    return sum(estimate_tokens(json.dumps(m, ensure_ascii=False)) + 4 for m in messages)


# ==========================================================================
# 2. 工具
# ==========================================================================
def _safe_path(relative: str) -> Path:
    if not relative or os.path.isabs(relative):
        raise PermissionError(f"只接受 sandbox 內的相對路徑，收到 {relative!r}")
    candidate = (SANDBOX / relative).resolve()
    if candidate != SANDBOX and SANDBOX not in candidate.parents:
        raise PermissionError(f"路徑逃出 sandbox：{relative!r}")
    return candidate


def tool_list_files() -> str:
    return "\n".join(sorted(p.name for p in SANDBOX.iterdir() if p.is_file()))


def tool_read_file(path: str, offset: int = 0, limit: int = 200) -> str:
    target = _safe_path(path)
    if not target.is_file():
        raise FileNotFoundError(f"找不到 {path!r}")
    lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    limit = max(1, min(int(limit), MAX_LINES))
    chunk = lines[offset : offset + limit]
    return (f"[{path} 第 {offset + 1}-{offset + len(chunk)} 行，共 {len(lines)} 行]\n" + "\n".join(chunk))


def tool_grep(path: str, pattern: str) -> str:
    target = _safe_path(path)
    if not target.is_file():
        raise FileNotFoundError(f"找不到 {path!r}")
    try:
        regex = re.compile(pattern)
    except re.error as error:
        raise ValueError(f"不是合法的正規表達式：{error}") from error
    lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    hits = [(i + 1, line) for i, line in enumerate(lines) if regex.search(line)]
    if not hits:
        return f"沒有符合 {pattern!r} 的行（共 {len(lines)} 行）"
    shown = "\n".join(f"{number}: {line}" for number, line in hits[:20])
    if len(hits) > 20:
        shown += f"\n...（共 {len(hits)} 行符合，只顯示前 20 行）"
    return shown


TOOLS = {
    "list_files": {
        "description": "列出 sandbox 裡的檔案。",
        "parameters": {"type": "object", "properties": {}, "required": []},
        "run": tool_list_files,
    },
    "read_file": {
        "description": "讀取檔案。一次只讀一段（offset/limit 以行為單位），不要一次讀完整個大檔案。",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "offset": {"type": "integer", "description": "從第幾行開始（0 起算）"},
                "limit": {"type": "integer", "description": "讀幾行，預設 200"},
            },
            "required": ["path"],
        },
        "run": tool_read_file,
    },
    "grep": {
        "description": "在檔案裡搜尋正規表達式，回傳符合的行與行號。先搜再讀，比整檔讀進來便宜得多。",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string"}, "pattern": {"type": "string"}},
            "required": ["path", "pattern"],
        },
        "run": tool_grep,
    },
}


def tool_schemas(provider: str) -> list[dict]:
    if provider == "anthropic":
        return [{"name": n, "description": s["description"], "input_schema": s["parameters"]} for n, s in TOOLS.items()]
    return [{"type": "function", "function": {"name": n, "description": s["description"], "parameters": s["parameters"]}}
            for n, s in TOOLS.items()]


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
# 3. ContextManager：這一層的主角
# ==========================================================================
class ContextOverflow(Exception):
    pass


def is_tool_result(message: dict) -> bool:
    if message.get("role") == "tool":
        return True
    content = message.get("content")
    return message.get("role") == "user" and isinstance(content, list) and any(
        isinstance(block, dict) and block.get("type") == "tool_result" for block in content
    )


def tool_uses(message: dict) -> list[dict]:
    if message.get("role") != "assistant":
        return []
    content = message.get("content")
    if isinstance(content, list):
        return [b for b in content if isinstance(b, dict) and b.get("type") == "tool_use"]
    return message.get("tool_calls") or []


def group_turns(messages: list[dict]) -> list[list[dict]]:
    """一個「回合」= assistant 的 tool_use + 它對應的 tool_result。

    要丟東西只能整組丟，不然會留下孤兒 tool_result，API 會回 400。
    """
    groups: list[list[dict]] = []
    for message in messages:
        if groups and is_tool_result(message):
            groups[-1].append(message)
        else:
            groups.append([message])
    return groups


def stub(text: str) -> str:
    first = text.replace("\n", " ")[:60]
    return f"[已省略 {len(text):,} 字元：{first}...]"


def mask_tool_results(messages: list[dict], keep_recent: int = 2) -> list[dict]:
    result_indexes = [i for i, m in enumerate(messages) if is_tool_result(m)]
    to_mask = set(result_indexes[:-keep_recent]) if len(result_indexes) > keep_recent else set()
    masked = []
    for i, message in enumerate(messages):
        if i not in to_mask:
            masked.append(message)
            continue
        copy = dict(message)
        if copy.get("role") == "tool":
            copy["content"] = stub(str(copy.get("content") or ""))
        else:
            copy["content"] = [
                {**block, "content": stub(str(block.get("content") or ""))}
                if isinstance(block, dict) and block.get("type") == "tool_result" else block
                for block in copy["content"]
            ]
        masked.append(copy)
    return masked


def summarize_groups(groups: list[list[dict]]) -> str:
    names: Counter = Counter()
    chars = 0
    for group in groups:
        for message in group:
            for block in tool_uses(message):
                names[block.get("name") or (block.get("function") or {}).get("name")] += 1
            if is_tool_result(message):
                chars += len(json.dumps(message, ensure_ascii=False))
    detail = "、".join(f"{name}×{count}" for name, count in names.items()) or "無"
    return f"[先前對話摘要] 已呼叫 {sum(names.values())} 次工具（{detail}），處理約 {chars:,} 字元。細節已省略。"


def with_summary(first: dict, summary: str) -> dict:
    copy = dict(first)
    if isinstance(copy.get("content"), str):
        copy["content"] = copy["content"] + "\n\n" + summary
    return copy


def drop_groups(messages: list[dict], keep_groups: int) -> list[dict]:
    groups = group_turns(messages)
    if len(groups) <= keep_groups + 1:
        return messages
    kept = [groups[0]] + groups[-keep_groups:]
    return [message for group in kept for message in group]


def summarize_groups_top(messages: list[dict], keep_groups: int) -> list[dict]:
    groups = group_turns(messages)
    if len(groups) <= keep_groups + 1:
        return messages
    summary = summarize_groups(groups[1:-keep_groups])
    kept = [with_summary(groups[0][0], summary)] + [m for g in groups[-keep_groups:] for m in g]
    return kept


class ContextManager:
    """策略不是互斥的，是一條階梯：先遮罩，不夠再丟，再不夠才摘要。

    遮罩最便宜（結構不動），丟掉會失憶，摘要要再花一次模型呼叫。
    """

    LADDER = ("mask", "drop", "summary")

    def __init__(self, strategy: str, budget: int):
        self.strategy = strategy
        self.budget = budget

    def prepare(self, messages: list[dict]) -> tuple[list[dict], dict]:
        raw = estimate_messages(messages)
        if raw <= self.budget:
            return messages, {"raw": raw, "used": raw, "action": "noop"}

        if self.strategy == "none":
            raise ContextOverflow(raw)

        prepared = messages
        applied: list[str] = []
        for level in self.LADDER[self.LADDER.index(self.strategy) :]:
            if estimate_messages(prepared) <= self.budget:
                break
            prepared = self._apply(level, prepared)
            applied.append(level)

        used = estimate_messages(prepared)
        if used > self.budget:
            raise ContextOverflow(used)
        return prepared, {"raw": raw, "used": used, "action": " → ".join(applied)}

    def _apply(self, level: str, messages: list[dict]) -> list[dict]:
        if level == "mask":
            return mask_tool_results(messages)
        if level == "drop":
            for keep in (4, 3, 2):
                candidate = drop_groups(messages, keep)
                if estimate_messages(candidate) <= self.budget:
                    return candidate
            return drop_groups(messages, 2)
        return summarize_groups_top(messages, 2)


# ==========================================================================
# 4. 請求 / 傳輸（同前幾層）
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
    conn = http.client.HTTPSConnection(parts.hostname, parts.port, timeout=120)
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
                turn.tools[obj.get("index", 0)] = {"id": block.get("id"), "name": block.get("name"), "args_text": ""}
        elif kind == "content_block_delta":
            delta = obj.get("delta") or {}
            if delta.get("type") == "text_delta":
                piece = delta.get("text") or ""
                turn.text.append(piece)
                print(piece, end="", flush=True)
            elif delta.get("type") == "input_json_delta":
                slot = turn.tools.setdefault(obj.get("index", 0), {"id": None, "name": None, "args_text": ""})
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
            slot = turn.tools.setdefault(call.get("index", 0), {"id": None, "name": None, "args_text": ""})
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
# 5. 假模型劇本
# ==========================================================================
def _sse(event: str, obj: dict) -> str:
    head = f"event: {event}\n" if event else ""
    return head + "data: " + json.dumps(obj, ensure_ascii=False) + "\n\n"


def mock_frames(provider: str, model: str, text: str, calls: list[tuple[str, dict]]) -> list[str]:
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


ERROR_LINE = re.compile(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) ERROR")


def answer_from(results: list[str]) -> str:
    stamps = sorted({m.group(1) for r in results for m in ERROR_LINE.finditer(r)})
    if not stamps:
        return "我在讀到的內容裡沒有看到 ERROR。"
    return f"總共找到 {len(stamps)} 個 ERROR，最早一個發生在 {stamps[0]}。"


def mock_next(scenario: str, step: int, results: list[str]) -> dict:
    if scenario == "grep":
        if step == 1:
            return {"text": "先搜尋，不要整檔讀進來。", "calls": [("grep", {"path": "big_log.txt", "pattern": "ERROR"})]}
        if step == 2:
            first = re.search(r"^(\d+):", results[0], re.M) if results else None
            line_no = int(first.group(1)) if first else 1
            return {"text": "看一下第一筆的上下文。",
                    "calls": [("read_file", {"path": "big_log.txt", "offset": max(0, line_no - 3), "limit": 6})]}
        return {"text": answer_from(results), "calls": []}

    # scan：老實地一段一段讀（合理，但很貴）
    if step <= 5:
        return {"text": "", "calls": [("read_file", {"path": "big_log.txt", "offset": (step - 1) * 200, "limit": 200})]}
    return {"text": answer_from(results), "calls": []}


# ==========================================================================
# 6. 主流程
# ==========================================================================
def main() -> int:
    parser = argparse.ArgumentParser(description="Layer 4: context 管理")
    parser.add_argument("prompt", nargs="?", default="big_log.txt 裡有幾個 ERROR？最早的是什麼時候？")
    parser.add_argument("--system", default=None)
    parser.add_argument("--max-tokens", type=int, default=512)
    parser.add_argument("--max-steps", type=int, default=8)
    parser.add_argument("--budget", type=int, default=9000, help="context 預算（估算 token）")
    parser.add_argument("--strategy", choices=["none", "mask", "drop", "summary"], default="mask")
    parser.add_argument("--mock", action="store_true")
    parser.add_argument("--scenario", choices=["scan", "grep"], default="scan")
    parser.add_argument("--show-context", action="store_true", help="印出送出去的 messages 摘要")
    parser.add_argument("--delay", type=float, default=0.0005)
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
    ctx = ContextManager(args.strategy, args.budget)
    total_input = 0
    total_raw = 0
    peak = 0
    results: list[str] = []
    final_text = ""
    reason = "max_steps"

    print(f"策略：{args.strategy}    預算：{args.budget:,} tokens    sandbox：{SANDBOX.name}")
    print(f"使用者：{args.prompt}")
    if args.mock:
        print(f"(mock：劇本 = {args.scenario}，工具是真的會跑)")

    for step in range(1, args.max_steps + 1):
        print(f"\n── step {step} " + "─" * 50)
        try:
            prepared, report = ctx.prepare(messages)
        except ContextOverflow as overflow:
            print(f"[context] 需要 {overflow.args[0]:,} tokens，預算 {args.budget:,}")
            print("\n這就是真正的錯誤（API 會回 HTTP 400）：")
            print(f'  {{"type":"error","error":{{"type":"invalid_request_error",')
            print(f'   "message":"prompt is too long: {overflow.args[0]:,} tokens > {args.budget:,} maximum"}}}}')
            print("\n模型沒有變笨，是你的歷史太重了。換一個策略再跑一次：")
            print("  python main.py --mock --strategy mask")
            print("  python main.py --mock --strategy summary")
            print("  python main.py --mock --scenario grep     ← 最好的策略：根本不要讀進來")
            reason = "overflow"
            break

        total_input += report["used"]
        total_raw += report["raw"]
        peak = max(peak, report["used"])
        note = "" if report["action"] == "noop" else f"｜原始 {report['raw']:,}，{report['action']}"
        print(f"[context] {report['used']:,} tokens{note}")

        if args.show_context:
            for message in prepared:
                role = message.get("role")
                size = len(json.dumps(message, ensure_ascii=False))
                print(f"    {role:9s} {size:>7,} 字元")

        body = build_body(provider, model, prepared, args.system, args.max_tokens)
        if args.mock:
            spec = mock_next(args.scenario, step, results)
            chunks = mock_chunks(mock_frames(provider, model, spec["text"], spec["calls"]), args.delay)
        else:
            chunks = http_chunks(url, headers, json.dumps(body, ensure_ascii=False).encode("utf-8"))

        turn = collect(provider, chunks)
        print()
        messages.append(assistant_message(provider, turn))

        calls = turn.tool_list()
        if not calls:
            final_text = "".join(turn.text)
            reason = "model_done"
            break

        for call in calls:
            raw_args = call["args_text"] or "{}"
            print(f"[呼叫] {call['name']}({raw_args})")
            result = execute_tool(call["name"], raw_args)
            results.append(result)
            print(f"[結果] {len(result):,} 字元｜{result.splitlines()[0][:70]}")
            append_tool_result(provider, messages, call, result)

    print("\n" + "=" * 62)
    if reason == "overflow":
        print("結果：在第 %d 步爆掉（策略 %s）" % (step, args.strategy))
    else:
        print("結束原因：", {"model_done": "模型說完了", "max_steps": "撞到步數上限"}[reason])
        print(f"回答：{final_text}")
    print(f"送出的 input tokens 總計：{total_input:,}（單次最高 {peak:,}）")
    if total_raw > total_input:
        print(f"如果什麼都不做，會送出：{total_raw:,}（省下 {total_raw - total_input:,}，{(1 - total_input / total_raw) * 100:.0f}%）")
    if reason != "overflow":
        print(f"歷史最後大小：{estimate_messages(messages):,} tokens（存在本地，沒送出去的部分不算錢）")
    print("=" * 62)
    if reason != "overflow":
        print("你送出去的總量，比歷史最後大小大得多：每一輪都重送一次，這就是平方成長。")
    return 0


# ==========================================================================
# 7. 訊息組裝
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
        if messages and is_tool_result(messages[-1]):
            messages[-1]["content"].append({"type": "tool_result", "tool_use_id": call["id"], "content": result})
        else:
            messages.append({"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": call["id"], "content": result}]})
    else:
        messages.append({"role": "tool", "tool_call_id": call["id"], "content": result})


if __name__ == "__main__":
    raise SystemExit(main())
