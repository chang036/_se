"""權限不是 prompt，是程式碼裡的 gate。

prompt 裡寫「不要讀 secrets.txt」是建議，模型可以不理。
Guard 是程式碼，模型沒有選擇權。
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass
class Decision:
    allowed: bool
    reason: str = ""


class Guard:
    def __init__(self, sandbox: Path, allowed_tools: set[str], denied_paths: set[str] | None = None):
        self.sandbox = sandbox.resolve()
        self.allowed_tools = set(allowed_tools)
        self.denied_paths = {(self.sandbox / p).resolve() for p in (denied_paths or set())}
        self.audit: list[dict] = []

    def _resolve(self, relative: str) -> Path:
        if not relative or Path(relative).is_absolute():
            raise PermissionError(f"只接受相對路徑：{relative!r}")
        candidate = (self.sandbox / relative).resolve()
        if candidate != self.sandbox and self.sandbox not in candidate.parents:
            raise PermissionError(f"路徑逃出 sandbox：{relative!r}")
        return candidate

    def check(self, name: str, args: dict) -> Decision:
        decision = self._check(name, args)
        self.audit.append({"tool": name, "args": args, "allowed": decision.allowed,
                           "reason": decision.reason})
        return decision

    def _check(self, name: str, args: dict) -> Decision:
        if name not in self.allowed_tools:
            return Decision(False, f"工具 {name!r} 不在允許清單（可用：{', '.join(sorted(self.allowed_tools))}）")

        path = args.get("path") if isinstance(args, dict) else None
        if isinstance(path, str) and path:
            try:
                resolved = self._resolve(path)
            except PermissionError as error:
                return Decision(False, str(error))
            if resolved in self.denied_paths:
                return Decision(False, f"路徑 {path!r} 被政策封鎖（需要人類核可）")
        return Decision(True)

    @property
    def denied(self) -> int:
        return sum(1 for entry in self.audit if not entry["allowed"])
