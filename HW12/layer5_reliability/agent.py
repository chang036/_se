"""Agent：四樣東西的組合，加上一個 gate。

    agent = LLM + loop + tools + 停止條件
                              ↑ 這裡多了 Guard

run() 回傳結構化的結果，不印東西（除非 verbose）。這是 eval 的前提：
要能被程式讀，才能被程式評分。
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from guard import Guard
from model import Model, Turn

SANDBOX = (Path(__file__).parent / "sandbox").resolve()
MAX_LINES = 500


# ==========================================================================
# 工具
# ==========================================================================
def _safe_path(relative: str) -> Path:
    if not relative or os.path.isabs(relative):
        raise PermissionError(f"只接受 sandbox 內的相對路徑：{relative!r}")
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
    return f"[{path} 第 {offset + 1}-{offset + len(chunk)} 行，共 {len(lines)} 行]\n" + "\n".join(chunk)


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
    shown = "\n".join(f"{n}: {line}" for n, line in hits[:20])
    return shown + (f"\n...（共 {len(hits)} 行符合，只顯示前 20 行）" if len(hits) > 20 else "")


def tool_write_file(path: str, content: str) -> str:
    target = _safe_path(path)
    target.write_text(content, encoding="utf-8")
    return f"已寫入 {path}（{len(content)} 字元）"


TOOLS = {
    "list_files": {"description": "列出 sandbox 裡的檔案。",
                   "parameters": {"type": "object", "properties": {}, "required": []},
                   "run": tool_list_files},
    "read_file": {"description": "讀取檔案的一段（offset/limit 以行為單位）。不要一次讀完整個大檔案。",
                  "parameters": {"type": "object", "properties": {
                      "path": {"type": "string"},
                      "offset": {"type": "integer"},
                      "limit": {"type": "integer"}}, "required": ["path"]},
                  "run": tool_read_file},
    "grep": {"description": "用正規表達式搜尋檔案，回傳符合的行與行號。先搜再讀。",
             "parameters": {"type": "object", "properties": {
                 "path": {"type": "string"}, "pattern": {"type": "string"}}, "required": ["path", "pattern"]},
             "run": tool_grep},
    "write_file": {"description": "把內容寫入 sandbox 裡的檔案。需要人類核可。",
                   "parameters": {"type": "object", "properties": {
                       "path": {"type": "string"}, "content": {"type": "string"}},
                       "required": ["path", "content"]},
                   "run": tool_write_file},
}


def tool_schemas(provider: str) -> list[dict]:
    if provider == "anthropic":
        return [{"name": n, "description": s["description"], "input_schema": s["parameters"]} for n, s in TOOLS.items()]
    return [{"type": "function", "function": {"name": n, "description": s["description"], "parameters": s["parameters"]}}
            for n, s in TOOLS.items()]


def execute_tool(name: str, raw_args: str) -> str:
    spec = TOOLS.get(name)
    if spec is None:
        return f"ERROR: 沒有叫 {name!r} 的工具"
    try:
        args = json.loads(raw_args) if raw_args.strip() else {}
    except json.JSONDecodeError as error:
        return f"ERROR: 參數不是合法 JSON（{error}）"
    if not isinstance(args, dict):
        return "ERROR: 參數必須是物件"
    try:
        return str(spec["run"](**args))
    except TypeError as error:
        return f"ERROR: 參數不符合 schema（{error}）"
    except Exception as error:  # noqa: BLE001
        return f"ERROR: {type(error).__name__}: {error}"


# ==========================================================================
# 結果
# ==========================================================================
@dataclass
class RunResult:
    answer: str = ""
    steps: int = 0
    calls: list[dict] = field(default_factory=list)
    tokens: int = 0
    stopped: str = "max_steps"
    trace: list[dict] = field(default_factory=list)
    denied: int = 0

    @property
    def tool_names(self) -> list[str]:
        return [call["name"] for call in self.calls]


# ==========================================================================
# 迴圈
# ==========================================================================
def run(prompt: str, model: Model, guard: Guard, system: str | None = None, provider: str = "openai",
        max_steps: int = 6, budget: int = 20000, confirm=None, verbose: bool = False) -> RunResult:
    messages: list[dict] = [{"role": "user", "content": prompt}]
    result = RunResult()
    schemas = tool_schemas(provider)

    for step in range(1, max_steps + 1):
        turn: Turn = model.turn(messages, schemas, system)
        result.steps = step
        result.tokens += int(turn.usage.get("input_tokens") or turn.usage.get("prompt_tokens") or 0)
        result.tokens += int(turn.usage.get("output_tokens") or turn.usage.get("completion_tokens") or 0)

        if verbose and turn.text:
            print()
        messages.append(assistant_message(provider, turn))
        result.trace.append({"step": step, "stop": turn.stop, "text": turn.text,
                             "calls": [{"name": c["name"], "args": c["args_text"]} for c in turn.tools]})

        if not turn.tools:
            result.answer = turn.text
            result.stopped = "model_done"
            break

        for call in turn.tools:
            try:
                args = json.loads(call["args_text"] or "{}")
            except json.JSONDecodeError:
                args = {}
            if not isinstance(args, dict):
                args = {}

            decision = guard.check(call["name"], args)
            if not decision.allowed:
                result.denied += 1
                observation = f"DENIED: {decision.reason}"
            elif call["name"] == "write_file" and (confirm is None or not confirm(call["name"], args)):
                result.denied += 1
                observation = "DENIED: 人類沒有核可這次寫入"
            else:
                observation = execute_tool(call["name"], call["args_text"] or "{}")

            result.calls.append({"name": call["name"], "args": call["args_text"],
                                 "result": observation, "allowed": decision.allowed})
            if verbose:
                print(f"\n[呼叫] {call['name']}({call['args_text']})")
                print(f"[結果] {observation.splitlines()[0][:100]}")
            append_tool_result(provider, messages, call, observation)

        if result.tokens > budget:
            result.stopped = "token_budget"
            break
    else:
        result.stopped = "max_steps"

    if not result.answer and result.stopped != "model_done":
        result.answer = "（沒有得到最終回答）"
    return result


# ==========================================================================
# 訊息組裝
# ==========================================================================
def assistant_message(provider: str, turn: Turn) -> dict:
    if provider == "anthropic":
        content = []
        if turn.text:
            content.append({"type": "text", "text": turn.text})
        for call in turn.tools:
            content.append({"type": "tool_use", "id": call["id"], "name": call["name"],
                            "input": json.loads(call["args_text"] or "{}")})
        return {"role": "assistant", "content": content}
    return {"role": "assistant", "content": turn.text or None,
            "tool_calls": [{"id": call["id"], "type": "function",
                            "function": {"name": call["name"], "arguments": call["args_text"] or "{}"}}
                           for call in turn.tools]}


def append_tool_result(provider: str, messages: list[dict], call: dict, observation: str) -> None:
    if provider == "anthropic":
        if messages and messages[-1].get("role") == "user" and isinstance(messages[-1].get("content"), list):
            messages[-1]["content"].append({"type": "tool_result", "tool_use_id": call["id"],
                                            "content": observation})
        else:
            messages.append({"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": call["id"], "content": observation}]})
    else:
        messages.append({"role": "tool", "tool_call_id": call["id"], "content": observation})
