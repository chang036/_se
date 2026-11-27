# agent-from-scratch

把「LLM API → Agent」拆成六層，每一層都小到可以在一個下午跑起來、也小到可以寫成一章。

## 為什麼是循環，不是階梯

```
對話  →  程式  →  書  →  對話 …
 │        │        │
問出邊界  讓抽象洩漏  把漏洞補成定義
```

- **對話**負責問出你沒想到的邊界條件（成本、失敗、例外）。
- **程式**負責讓「抽象洩漏」：context 爆掉、tool 回傳格式不對、迴圈停不下來。
- **書**負責把跑過的東西寫成別人（和三個月後的你）看得懂的定義。

每一層都固定產出三樣，缺一不可：

| 產出 | 位置 | 作用 |
|---|---|---|
| 能跑的程式 | `layerN_*/` | 證明你真的懂 |
| 解釋 | `book/NN-*.md` | 逼你把名詞定義清楚 |
| 答不出的問題 | `notes/questions.md` | 下一圈對話的燃料 |

## 六層地圖

| 層 | 主題 | 你會撞到的東西 | 過關標準 |
|---|---|---|---|
| 0 | 一次 HTTP POST | request/response 形狀、`stop_reason`、無狀態 | 不看 SDK 也能手寫 body |
| 1 | Streaming | SSE、`delta`、半個 JSON | 能讓 token 一個個印出來 |
| 2 | Tool use | schema、`tool_use` / `tool_result` 配對 | 模型能呼叫一個真的函式 |
| 3 | Agent loop | 狀態機、最大步數、把錯誤當 observation | 它能自己決定什麼時候停 |
| 4 | Context 管理 | token 預算、壓縮、外部記憶 | 跑 20 回合不爆 |
| 5 | 可靠度 | trace、eval、權限 | 能說出「這次改動是變好還是變差」 |

## 現在在哪

- [x] Layer 0 — 可以跑（`--mock` 不需金鑰）
- [x] Layer 1 — streaming（`--mock` 不需金鑰）
- [x] Layer 2 — tool use（`--mock` 不需金鑰，工具會真的執行）
- [x] Layer 3 — agent loop（含 trace.jsonl 與三個停止條件）
- [x] Layer 4 — context（四種策略 + 自動升級，`--scenario grep` 對照）
- [x] Layer 5 — 可靠度（7 案例、baseline 6/7 → hardened 7/7、Guard、CI gate、33 個測試）
- [ ] 下一步：把 `--real` 打開，用真的模型重跑一次 eval

## 你現在有的東西

```
agent = LLM + loop + tools + 停止條件
        (0-2)  (3)    (2)      (3)

外面包著：
  trace          每一輪發生什麼事        (3)
  context 管理   歷史不會壓垮它          (4)
  eval           改動有沒有變好          (5)
  Guard          模型不能越過的能力邊界   (5)
```

## 跑起來

```powershell
cd C:\Users\charl\agent-from-scratch

# 1. 先不連網，看清楚 request / response 長什麼樣
python layer0_http/main.py --mock "什麼是 token"

# 2. 看串流怎麼把碎片拼回來（--raw 連 chunk 邊界都印）
python layer1_streaming/main.py --mock --raw

# 3. 讓模型要求你做事（工具是真的會執行）
python layer2_tools/main.py --mock --raw

# 4. 把一輪變成迴圈（--scenario retry / stuck 看失敗模式）
python layer3_agent/main.py --mock --scenario retry

# 5. 看歷史怎麼變重，以及四種省法
python layer4_context/main.py --mock --strategy none
python layer4_context/main.py --mock --scenario grep --strategy none

# 6. 跑 eval：先看它紅燈，再看它變綠（報告寫在 layer5_reliability 裡）
cd layer5_reliability
python eval.py --variant baseline
python eval.py --variant hardened
python test_reliability.py        # 33 個測試
python trace.py ../layer3_agent/trace.jsonl --check
cd ..

# 7. 真的要打 API 時
Copy-Item env.example.ps1 env.ps1   # 填金鑰
. .\env.ps1
python layer0_http/main.py "用一句話解釋 token"
```

支援兩種 API 形狀，用 `LLM_PROVIDER` 切換：

| 變數 | openai（含相容 API） | anthropic |
|---|---|---|
| `LLM_BASE_URL` | `https://api.openai.com/v1` | `https://api.anthropic.com` |
| `LLM_MODEL` | 例：`gpt-4o-mini` | 例：`claude-sonnet-4-5` |
| 金鑰 header | `Authorization: Bearer` | `x-api-key` |

> 模型名稱會過期，以你帳號實際可用者為準。用 OpenAI 相容端點（DeepSeek、Groq、Ollama、vLLM…）時，只要改 `LLM_BASE_URL` 和 `LLM_MODEL`。

## 三條規則

1. **先 mock 再真打。** 先看懂形狀，再看真實輸出，不然錯誤訊息會蓋掉你的理解。
2. **問題先寫，答案後查。** 每層結束前把答不出的寫進 `notes/questions.md`，不要當場 Google。那是下一圈的入口。
3. **書只寫跑過的東西。** 沒跑過的段落，寫出來一定是錯的。
