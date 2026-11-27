#!/usr/bin/env python3
"""Layer 0 — 一次 HTTP POST。

沒有 SDK、沒有框架、沒有 agent。只有：
    dict  ->  json  ->  bytes  ->  HTTPS  ->  bytes  ->  json  ->  dict

跑法：
    python main.py --mock                 # 不連網，先看清楚 request / response 的形狀
    python main.py "用一句話解釋 token"     # 真的打 API（需要設好環境變數）

環境變數：
    LLM_PROVIDER = openai | anthropic     （預設 openai）
    LLM_BASE_URL = https://api.openai.com/v1
    LLM_API_KEY  = sk-...
    LLM_MODEL    = gpt-4o-mini
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

if os.name == "nt" and sys.stdout.isatty():
    try:  # 讓舊的 cmd 主控台也用 UTF-8 顯示
        import ctypes

        ctypes.windll.kernel32.SetConsoleOutputCP(65001)
    except Exception:
        pass

if hasattr(sys.stdout, "reconfigure"):
    # Windows 主控台預設是 cp950，強制 UTF-8 才不會把中文印成亂碼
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


def mask(secret: str) -> str:
    if not secret:
        return "(not set)"
    if len(secret) <= 10:
        return "*" * len(secret)
    return secret[:6] + "..." + secret[-4:]


def build_body(provider: str, model: str, prompt: str, system: str | None, max_tokens: int) -> dict:
    if provider == "anthropic":
        body = {
            "model": model,
            "max_tokens": max_tokens,
            "messages": [{"role": "user", "content": prompt}],
        }
        if system:
            body["system"] = system  # anthropic 把 system 放在最外層，不是 messages 裡
        return body

    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})
    return {"model": model, "max_tokens": max_tokens, "messages": messages}


def build_headers(provider: str, api_key: str) -> dict:
    if provider == "anthropic":
        return {
            "content-type": "application/json",
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
        }
    return {
        "content-type": "application/json",
        "authorization": f"Bearer {api_key}",
    }


def mock_payload(provider: str, model: str, prompt: str) -> dict:
    """假的回應。故意長得跟真的一樣，包含兩個 provider 不同的形狀。"""
    n = len(prompt)
    if provider == "anthropic":
        return {
            "id": "msg_mock_0001",
            "type": "message",
            "role": "assistant",
            "model": model,
            "content": [{"type": "text", "text": f"[mock] 收到 {n} 個字元的 prompt。這裡沒有連網。"}],
            "stop_reason": "end_turn",
            "stop_sequence": None,
            "usage": {"input_tokens": 12, "output_tokens": 24},
        }
    return {
        "id": "chatcmpl-mock",
        "object": "chat.completion",
        "model": model,
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": f"[mock] 收到 {n} 個字元的 prompt。這裡沒有連網。"},
            }
        ],
        "usage": {"prompt_tokens": 12, "completion_tokens": 24, "total_tokens": 36},
    }


def summarize(provider: str, payload: dict) -> tuple[str, str | None, dict]:
    if provider == "anthropic":
        blocks = payload.get("content") or []
        text = "".join(b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text")
        return text, payload.get("stop_reason"), payload.get("usage") or {}

    choice = (payload.get("choices") or [{}])[0]
    message = choice.get("message") or {}
    text = message.get("content") or ""
    if isinstance(text, list):  # 有些相容 API 會回 content blocks
        text = "".join(b.get("text", "") for b in text if isinstance(b, dict))
    return text, choice.get("finish_reason"), payload.get("usage") or {}


def main() -> int:
    parser = argparse.ArgumentParser(description="Layer 0: 一次 raw HTTP 呼叫")
    parser.add_argument("prompt", nargs="?", default="用一句話解釋什麼是 token。")
    parser.add_argument("--system", default=None)
    parser.add_argument("--max-tokens", type=int, default=256)
    parser.add_argument("--mock", action="store_true", help="不連網，用假回應")
    args = parser.parse_args()

    provider = os.environ.get("LLM_PROVIDER", "openai").strip().lower()
    if provider not in DEFAULTS:
        print(f"LLM_PROVIDER 只接受 {list(DEFAULTS)}，收到 {provider!r}")
        return 2

    cfg = DEFAULTS[provider]
    base_url = (os.environ.get("LLM_BASE_URL") or cfg["base_url"]).rstrip("/")
    model = os.environ.get("LLM_MODEL") or cfg["model"]
    api_key = os.environ.get("LLM_API_KEY", "").strip()

    if base_url.endswith(cfg["path"]):
        url = base_url
    else:
        url = base_url + cfg["path"]

    body = build_body(provider, model, args.prompt, args.system, args.max_tokens)
    headers = build_headers(provider, api_key)
    raw_out = json.dumps(body, ensure_ascii=False).encode("utf-8")

    print("=" * 62)
    print("[1] 我們送出的東西")
    print("=" * 62)
    print(f"POST {url}")
    print("headers:")
    for k, v in headers.items():
        if k in ("authorization", "x-api-key"):
            print(f"  {k}: {mask(v) if api_key else '(not set)'}")
        else:
            print(f"  {k}: {v}")
    print(f"body ({len(raw_out)} bytes):")
    print(json.dumps(body, ensure_ascii=False, indent=2))

    if args.mock:
        print("\n(mock 模式：跳過網路，直接給一個假的回應)\n")
        raw_in = json.dumps(mock_payload(provider, model, args.prompt), ensure_ascii=False)
    else:
        if not api_key:
            print("\nLLM_API_KEY 沒有設定。先跑 --mock，或設好環境變數再試。")
            return 2
        request = urllib.request.Request(url, data=raw_out, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                status = response.status
                raw_in = response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as error:
            print(f"\nHTTP {error.code} {error.reason}")
            print(error.read().decode("utf-8", errors="replace"))
            print("\n↑ 錯誤也是 JSON。看清楚 error.type，這是以後 retry 邏輯的輸入。")
            return 1
        except urllib.error.URLError as error:
            print(f"\n連不上：{error.reason}")
            return 1
        print(f"\nHTTP {status}\n")

    print("=" * 62)
    print("[2] 伺服器回來的原始 bytes")
    print("=" * 62)
    print(raw_in)

    payload = json.loads(raw_in)
    text, stop_reason, usage = summarize(provider, payload)

    print("\n" + "=" * 62)
    print("[3] 拆開來看")
    print("=" * 62)
    print(f"text        : {text}")
    print(f"stop_reason : {stop_reason}")
    print(f"usage       : {usage}")

    # 這一步是整個 agent 的種子：對話不存在於伺服器，存在於你下一次送的 body 裡。
    print("\n" + "=" * 62)
    print("[4] 如果現在要「再問一句」，第二次呼叫的 body 會長這樣")
    print("=" * 62)
    if provider == "anthropic":
        second = {
            "model": model,
            "max_tokens": args.max_tokens,
            "messages": [
                {"role": "user", "content": args.prompt},
                {"role": "assistant", "content": text},
                {"role": "user", "content": "（你的下一句話）"},
            ],
        }
    else:
        second = {"model": model, "max_tokens": args.max_tokens, "messages": []}
        if args.system:
            second["messages"].append({"role": "system", "content": args.system})
        second["messages"] += [
            {"role": "user", "content": args.prompt},
            {"role": "assistant", "content": text},
            {"role": "user", "content": "（你的下一句話）"},
        ]
    print(json.dumps(second, ensure_ascii=False, indent=2))
    print("\n伺服器不記得你。所謂「對話」，是你把歷史重送一次。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
