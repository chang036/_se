#!/usr/bin/env python3
"""Layer 1 — Streaming（SSE）。

Layer 0 是「等它全部想完，一次給你」。
Layer 1 是「它想到哪講到哪」——代價是：碎片要你自己拼。

跑法：
    python main.py --mock                  # 不連網，看它一個字一個字擠出來
    python main.py --mock --raw            # 連 chunk 邊界都印出來（會看到半個中文字）
    python main.py "用三句話解釋 SSE"        # 真的打 API

環境變數跟 layer 0 一樣：LLM_PROVIDER / LLM_BASE_URL / LLM_MODEL / LLM_API_KEY
"""
from __future__ import annotations

import argparse
import codecs
import http.client
import json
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

MOCK_TEXT = "串流的意思是你不用等它想完。第一個字大概三百毫秒就到了，剩下的慢慢來。"


# --------------------------------------------------------------------------
# 1. 請求：和 layer 0 幾乎一樣，只多了 "stream": true
# --------------------------------------------------------------------------
def build_body(provider: str, model: str, prompt: str, system: str | None, max_tokens: int) -> dict:
    if provider == "anthropic":
        body = {
            "model": model,
            "max_tokens": max_tokens,
            "stream": True,
            "messages": [{"role": "user", "content": prompt}],
        }
        if system:
            body["system"] = system
        return body

    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})
    return {
        "model": model,
        "max_tokens": max_tokens,
        "stream": True,
        # 沒有這一行，串流回應裡的 usage 會是空的。串流會「藏東西」，這是第一個例子。
        "stream_options": {"include_usage": True},
        "messages": messages,
    }


def build_headers(provider: str, api_key: str) -> dict:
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


# --------------------------------------------------------------------------
# 2. 解析器：把「一堆任意大小的 bytes」變成「一個一個 SSE 事件」
#
#    這裡有三層緩衝，少一層就會壞：
#      bytes --(utf-8 增量解碼)--> 字元 --(找 \n)--> 行 --(空行)--> 事件
# --------------------------------------------------------------------------
class SSEParser:
    def __init__(self) -> None:
        # 中文字在 UTF-8 是 3 bytes，chunk 剛好切在中間時，解碼器要記住「還沒收完」
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._buf = ""
        self._event: str | None = None
        self._data: list[str] = []

    def feed(self, chunk: bytes) -> list[tuple[str, str]]:
        self._buf += self._decoder.decode(chunk)
        events: list[tuple[str, str]] = []
        while True:
            idx = self._buf.find("\n")
            if idx == -1:
                break
            line, self._buf = self._buf[:idx], self._buf[idx + 1 :]
            if line.endswith("\r"):
                line = line[:-1]

            if line == "":  # 空行 = 一個事件結束
                if self._data:
                    events.append((self._event or "message", "\n".join(self._data)))
                self._event, self._data = None, []
            elif line.startswith(":"):
                continue  # 註解行，通常是 keep-alive 的 ": ping"
            elif ":" in line:
                field, _, value = line.partition(":")
                if value.startswith(" "):
                    value = value[1:]
                if field == "event":
                    self._event = value
                elif field == "data":
                    self._data.append(value)
        return events


# --------------------------------------------------------------------------
# 3. 兩種傳輸：真網路 / 假網路
# --------------------------------------------------------------------------
def http_chunks(url: str, headers: dict, payload: bytes, read_size: int = 64):
    """真的打 API。故意用小塊讀，讓「chunk 邊界」有機會落在奇怪的地方。"""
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


def mock_chunks(provider: str, model: str, delay: float):
    """假的 SSE 串流。刻意用怪異的 chunk 大小，切在中文字和 JSON 中間。"""
    pieces = list(MOCK_TEXT)
    frames: list[str] = []

    if provider == "anthropic":
        frames.append(
            "event: message_start\n"
            + "data: "
            + json.dumps(
                {
                    "type": "message_start",
                    "message": {
                        "id": "msg_mock_0001",
                        "type": "message",
                        "role": "assistant",
                        "model": model,
                        "content": [],
                        "usage": {"input_tokens": 12, "output_tokens": 1},
                    },
                },
                ensure_ascii=False,
            )
            + "\n\n"
        )
        frames.append(
            "event: content_block_start\n"
            + 'data: {"type":"content_block_start","index":0,"content_block":{"type":"text","text":""}}\n\n'
        )
        for piece in pieces:
            frames.append(
                "event: content_block_delta\n"
                + "data: "
                + json.dumps(
                    {
                        "type": "content_block_delta",
                        "index": 0,
                        "delta": {"type": "text_delta", "text": piece},
                    },
                    ensure_ascii=False,
                )
                + "\n\n"
            )
        frames.append(
            'event: content_block_stop\ndata: {"type":"content_block_stop","index":0}\n\n'
        )
        frames.append(
            "event: message_delta\n"
            + "data: "
            + json.dumps(
                {
                    "type": "message_delta",
                    "delta": {"stop_reason": "end_turn"},
                    "usage": {"output_tokens": len(pieces)},
                }
            )
            + "\n\n"
        )
        frames.append('event: message_stop\ndata: {"type":"message_stop"}\n\n')
    else:
        base = {
            "id": "chatcmpl-mock",
            "object": "chat.completion.chunk",
            "model": model,
        }
        frames.append(
            "data: "
            + json.dumps(
                {**base, "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}]}
            )
            + "\n\n"
        )
        for piece in pieces:
            frames.append(
                "data: "
                + json.dumps(
                    {**base, "choices": [{"index": 0, "delta": {"content": piece}, "finish_reason": None}]},
                    ensure_ascii=False,
                )
                + "\n\n"
            )
        frames.append(
            "data: "
            + json.dumps({**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
            + "\n\n"
        )
        # usage 是最後一個「沒有 choices」的 chunk。很多人寫 parser 時會在這裡爆掉。
        frames.append(
            "data: "
            + json.dumps(
                {
                    **base,
                    "choices": [],
                    "usage": {"prompt_tokens": 12, "completion_tokens": len(pieces), "total_tokens": 12 + len(pieces)},
                }
            )
            + "\n\n"
        )
        frames.append("data: [DONE]\n\n")

    raw = "".join(frames).encode("utf-8")
    sizes = [1, 2, 5, 3, 9, 1, 13, 4, 7, 2, 11, 64, 17, 128, 32, 256]  # 故意不規則
    offset, i = 0, 0
    while offset < len(raw):
        size = sizes[i % len(sizes)]
        yield raw[offset : offset + size]
        offset += size
        i += 1
        if delay:
            time.sleep(delay)


# --------------------------------------------------------------------------
# 4. 把事件翻譯成「文字片段」
# --------------------------------------------------------------------------
def read_piece(provider: str, event: str, data: str, state: dict) -> str | None:
    if data == "[DONE]":
        state["done"] = True
        return None

    try:
        obj = json.loads(data)
    except json.JSONDecodeError:
        # 這裡「不該」發生：SSE 的 data 一定是完整 JSON。
        # 如果發生了，代表你的緩衝邏輯有 bug，或某個 proxy 在亂動 body。
        state["bad_json"] = state.get("bad_json", 0) + 1
        return None

    if provider == "anthropic":
        kind = obj.get("type")
        if kind == "message_start":
            usage = (obj.get("message") or {}).get("usage") or {}
            state["usage"].update(usage)
        elif kind == "content_block_delta":
            delta = obj.get("delta") or {}
            if delta.get("type") == "text_delta":
                return delta.get("text") or None
            # 第 2 層會在這裡遇到 input_json_delta：tool 參數是一個字一個字傳的
        elif kind == "message_delta":
            state["stop"] = (obj.get("delta") or {}).get("stop_reason")
            state["usage"].update(obj.get("usage") or {})
        return None

    for choice in obj.get("choices") or []:
        delta = choice.get("delta") or {}
        if choice.get("finish_reason"):
            state["stop"] = choice["finish_reason"]
        if delta.get("content"):
            return delta["content"]
    if obj.get("usage"):
        state["usage"].update(obj["usage"])
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Layer 1: SSE streaming")
    parser.add_argument("prompt", nargs="?", default="用一句話解釋什麼是串流。")
    parser.add_argument("--system", default=None)
    parser.add_argument("--max-tokens", type=int, default=256)
    parser.add_argument("--mock", action="store_true", help="不連網")
    parser.add_argument("--raw", action="store_true", help="印出每個 chunk 的邊界與原始 bytes")
    parser.add_argument("--delay", type=float, default=0.01, help="mock 時每個 chunk 的間隔秒數")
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

    body = build_body(provider, model, args.prompt, args.system, args.max_tokens)
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers = build_headers(provider, api_key)

    if args.mock:
        chunks = mock_chunks(provider, model, args.delay)
        print(f"(mock 模式，provider={provider}，沒有連網)\n")
    else:
        if not api_key:
            print("LLM_API_KEY 沒有設定。先跑 --mock。")
            return 2
        chunks = http_chunks(url, headers, payload)
        print(f"POST {url}\n")

    sse = SSEParser()
    state: dict = {"usage": {}, "stop": None, "done": False}
    text: list[str] = []
    chunk_count = 0
    byte_count = 0
    t0 = time.perf_counter()
    ttft_ms: float | None = None

    print("[串流開始] ", end="", flush=True)
    try:
        for chunk in chunks:
            chunk_count += 1
            byte_count += len(chunk)
            if args.raw:
                preview = chunk[:60]
                more = "..." if len(chunk) > 60 else ""
                print(f"\n  -- chunk {chunk_count:03d}: {len(chunk)} bytes  {preview!r}{more}", flush=True)

            for event, data in sse.feed(chunk):
                piece = read_piece(provider, event, data, state)
                if piece:
                    if ttft_ms is None:
                        ttft_ms = (time.perf_counter() - t0) * 1000
                    text.append(piece)
                    print(piece, end="", flush=True)
    except KeyboardInterrupt:
        print("\n\n[中斷]")
        return 130
    except RuntimeError as error:
        print(f"\n\n{error}")
        return 1

    total_ms = (time.perf_counter() - t0) * 1000
    full_text = "".join(text)
    usage = state["usage"]
    out_tokens = usage.get("output_tokens") or usage.get("completion_tokens")

    print("\n")
    print("-" * 62)
    print(f"拼回來的文字 : {full_text}")
    print(f"chunk        : {chunk_count} 個，共 {byte_count} bytes")
    print(f"首字延遲 TTFT: {ttft_ms:.0f} ms" if ttft_ms is not None else "首字延遲 TTFT: 沒有收到文字")
    print(f"總時間       : {total_ms:.0f} ms")
    if out_tokens:
        gen_ms = max(total_ms - (ttft_ms or 0), 1)
        print(f"output tokens: {out_tokens}  → {out_tokens / (gen_ms / 1000):.1f} tok/s（扣掉 TTFT）")
    print(f"stop_reason  : {state['stop']}")
    if state.get("bad_json"):
        print(f"壞掉的 JSON  : {state['bad_json']} 個 ← 緩衝邏輯有問題")
    print("-" * 62)
    print("第 0 層要等全部跑完才看得到第一個字；這裡 TTFT 就是你看到的等待。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
