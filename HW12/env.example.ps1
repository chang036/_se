# 複製這份成 env.ps1，填好金鑰，然後在 PowerShell 裡：
#   . .\env.ps1
# env.ps1 已被 .gitignore 忽略，不會進版控。

# --- OpenAI 或任何 OpenAI 相容端點（DeepSeek / Groq / Ollama / vLLM …）---
$env:LLM_PROVIDER = "openai"
$env:LLM_BASE_URL = "https://api.openai.com/v1"
$env:LLM_MODEL    = "gpt-4o-mini"
$env:LLM_API_KEY  = "sk-..."

# --- Anthropic ---
# $env:LLM_PROVIDER = "anthropic"
# $env:LLM_BASE_URL = "https://api.anthropic.com"
# $env:LLM_MODEL    = "claude-sonnet-4-5"
# $env:LLM_API_KEY  = "sk-ant-..."
