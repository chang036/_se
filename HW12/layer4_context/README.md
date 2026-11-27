# Layer 4 — Context 管理

這一層只做一件事：讓 agent 在「歷史比預算還重」的時候活下來。

而且你會發現：最有效的策略不是壓縮，是**不要讀進來**。

## 跑

```powershell
python main.py --mock --strategy none       # 第 4 步撞牆（看真正的 400）
python main.py --mock --strategy mask       # 遮罩舊結果 → 活下來
python main.py --mock --strategy drop       # 丟舊回合 → 也活，但它會重讀
python main.py --mock --strategy summary    # 摘要 → 記得方向，忘記細節
python main.py --mock --scenario grep --strategy none   # 1,256 vs 28,003
python main.py --mock --strategy mask --show-context    # 看實際送出去的 messages
python test_context.py                      # 21 個測試（無孤兒 tool_result 等）
```

## 盯著看這五個地方

1. **`--strategy none` 的 step 4。** `需要 9,062 tokens，預算 9,000`。這就是真實 API 的 `prompt is too long`，不是模型變笨。
2. **`[context] 6,243 tokens｜原始 12,114，mask`。** 每一行都在告訴你：如果不管，這次會送多少。
3. **`--show-context` 的訊息列表。** 遮罩之後，舊的 tool 結果變成一兩百字元，但 `assistant` 和 `tool` 的配對還在。
4. **`--scenario grep` 的總計。** 1,256 tokens，而且**完全沒有觸發任何策略**。問題不是「怎麼壓縮」，是「為什麼要讀」。
5. **`drop` 的總 token 沒有比 `mask` 少。** 丟掉之後它會重讀同樣的內容。省 context ≠ 省錢。

## 三個動手練習

1. **把預算調到 3,000。** 跑 `--strategy mask`，看它自動升級成 `mask → drop`（或 `→ summary`）。策略是一條階梯，不是四個選項。
2. **把 `drop_groups` 改成按訊息丟。** 例如 `messages[::2]`，跑一次。看它怎麼產生孤兒 `tool_result`——然後把 `test_context.py` 的 `no_orphans` 測試加進去，讓它永遠不會再發生。
3. **加一個 `--scenario grep` 的反例。** 讓 mock 先用 `list_files`，再 `grep`，再 `read_file(offset, limit)`。數一下三步總共送多少 token。

## 五個問題（先自己答）

1. 為什麼 `messages[-6:]` 會 400？正確的丟法是什麼？
2. `mask` 和 `drop` 的差別？什麼情況 `drop` 反而更貴？
3. 為什麼 `grep` + 分段讀，比「讀進來再壓縮」好 20 倍？
4. 第一個 user 訊息為什麼不能丟？
5. context 太長會讓模型變笨，這對「要不要做 RAG」有什麼影響？

## 過關標準

能畫出「回合」的分組規則（assistant + 它的 tool_result），並解釋為什麼丟棄單位是回合而不是訊息。然後能說出：在你自己的專案裡，哪一個工具呼叫最該加 `offset/limit`。
