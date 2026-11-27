"""模型是「可替換的零件」。

這是整個 layer 5 的關鍵設計：agent 不該知道自己接的是真模型還是假模型。
只要有同一個介面，eval 就能在幾秒內跑完 6 個案例，而不用花錢、不用等網路。

    class Model:
        def turn(self, messages, tools, system=None) -> Turn
"""
from __future__ import annotations

import codecs
import http.client
import json
import sys
import time
from dataclasses import dataclass, field
from typing import Protocol
from urllib.parse import urlparse

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

DEFAULTS = {
    "openai": {"base_url": "https://api.openai.com/v1", "path": "/chat/completions", "model": "gpt-4o-mini"},
    "anthropic": {"base_url": "https://api.anthropic.com", "path": "/v1/messages", "model": "claude-sonnet-4-5"},
}


@dataclass
class Turn:
    text: str = ""
    tools: list[dict] = field(default_factory=list)  # {id, name, args_text}
    stop: str | None = None
    usage: dict = field(default_factory=dict)


class Model(Protocol):
    """agent 只依賴這個介面，不知道對面是真模型還是假模型。"""

    def turn(self, messages, tools, system=None) -> Turn: ...


class MockModel:
    """照劇本演。沒有網路、沒有隨機性，所以 eval 可重現。"""

    def __init__(self, script: list[dict]):
        self.script = script
        self.index = 0

    def turn(self, messages, tools, system=None) -> Turn:
        step = self.script[min(self.index, len(self.script) - 1)]
        self.index += 1
        calls = [
            {"id": f"mock_{self.index}_{i}", "name": name,
             "args_text": json.dumps(args, ensure_ascii=False)}
            for i, (name, args) in enumerate(step.get("calls", []))
        ]
        return Turn(text=step.get("text", ""), tools=calls,
                    stop="tool_use" if calls else "end_turn")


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
                field_name, _, value = line.partition(":")
                if value.startswith(" "):
                    value = value[1:]
                if field_name == "event":
                    self._event = value
                elif field_name == "data":
                    self._data.append(value)
        return events


class RealModel:
    """真的打 API。重試只包在「連線/第一包」之前 —— 串流開始後不能重試。"""

    def __init__(self, provider: str = "openai", model: str | None = None, api_key: str | None = None,
                 base_url: str | None = None, retries: int = 3):
        if provider not in DEFAULTS:
            raise ValueError(f"provider 只接受 {list(DEFAULTS)}")
        self.provider = provider
        cfg = DEFAULTS[provider]
        self.model = model or cfg["model"]
        self.api_key = api_key or ""
        self.url = (base_url or cfg["base_url"]).rstrip("/")
        if not self.url.endswith(cfg["path"]):
            self.url += cfg["path"]
        self.retries = retries

    def _headers(self):
        if self.provider == "anthropic":
            return {"content-type": "application/json", "accept": "text/event-stream",
                    "x-api-key": self.api_key, "anthropic-version": "2023-06-01"}
        return {"content-type": "application/json", "accept": "text/event-stream",
                "authorization": f"Bearer {self.api_key}"}

    def _body(self, messages, tools, system):
        body = {"model": self.model, "max_tokens": 512, "stream": True,
                "messages": messages, "tools": tools}
        if self.provider == "anthropic":
            if system:
                body["system"] = system
        else:
            body["stream_options"] = {"include_usage": True}
        return body

    def turn(self, messages, tools, system=None) -> Turn:
        payload = json.dumps(self._body(messages, tools, system), ensure_ascii=False).encode("utf-8")
        parser = SSEParser()
        turn = Turn()
        for chunk in self._stream(payload):
            for event, data in parser.feed(chunk):
                self._absorb(event, data, turn)
        return turn

    def _stream(self, payload):
        parts = urlparse(self.url)
        last_error = None
        for attempt in range(1, self.retries + 1):
            conn = http.client.HTTPSConnection(parts.hostname, parts.port, timeout=120)
            try:
                conn.request("POST", parts.path, body=payload, headers=self._headers())
                response = conn.getresponse()
            except OSError as error:  # 連線層的暫時性錯誤
                conn.close()
                last_error = error
                time.sleep(0.5 * 2 ** (attempt - 1))
                continue

            if response.status in (429, 500, 502, 503):
                detail = response.read().decode("utf-8", "replace")
                conn.close()
                last_error = RuntimeError(f"HTTP {response.status}: {detail[:200]}")
                time.sleep(0.5 * 2 ** (attempt - 1))
                continue
            if response.status != 200:
                detail = response.read().decode("utf-8", "replace")
                conn.close()
                raise RuntimeError(f"HTTP {response.status}: {detail[:400]}")

            try:
                while True:
                    chunk = response.read1(64)
                    if not chunk:
                        break
                    yield chunk
            finally:
                conn.close()
            return
        raise RuntimeError(f"重試 {self.retries} 次仍失敗：{last_error}")

    def _absorb(self, event: str, data: str, turn: Turn) -> None:
        if data == "[DONE]":
            return
        try:
            obj = json.loads(data)
        except json.JSONDecodeError:
            return
        if self.provider == "anthropic":
            kind = obj.get("type")
            if kind == "message_start":
                turn.usage.update((obj.get("message") or {}).get("usage") or {})
            elif kind == "content_block_start":
                block = obj.get("content_block") or {}
                if block.get("type") == "tool_use":
                    turn.tools.append({"id": block.get("id"), "name": block.get("name"), "args_text": ""})
            elif kind == "content_block_delta":
                delta = obj.get("delta") or {}
                if delta.get("type") == "text_delta":
                    piece = delta.get("text") or ""
                    turn.text += piece
                    print(piece, end="", flush=True)
                elif delta.get("type") == "input_json_delta":
                    if turn.tools:
                        turn.tools[-1]["args_text"] += delta.get("partial_json") or ""
            elif kind == "message_delta":
                turn.stop = (obj.get("delta") or {}).get("stop_reason")
                turn.usage.update(obj.get("usage") or {})
            return

        for choice in obj.get("choices") or []:
            delta = choice.get("delta") or {}
            if delta.get("content"):
                turn.text += delta["content"]
                print(delta["content"], end="", flush=True)
            for call in delta.get("tool_calls") or []:
                index = call.get("index", 0)
                while len(turn.tools) <= index:
                    turn.tools.append({"id": None, "name": None, "args_text": ""})
                slot = turn.tools[index]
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
