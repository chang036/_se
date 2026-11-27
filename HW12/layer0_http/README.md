# Layer 0 — 一次 HTTP POST

這一層只做一件事：把「呼叫 LLM」還原成一個 HTTPS 請求。

沒有 SDK、沒有 `client.messages.create()`、沒有框架。只有 `dict → json → bytes → HTTPS → bytes → json → dict`。

## 跑

```powershell
python main.py --mock "什麼是 token"          # 不連網
python main.py "什麼是 token"                 # 需要 LLM_API_KEY
python main.py --system "你只回答一個句子" "什麼是 token"
```

> 用 PowerShell 管線（`| Out-String`、`| Tee-Object`）時如果中文變亂碼，先 `chcp 65001`。這是 PowerShell 5.1 讀取原生程式輸出的老問題，不是程式的錯。

## 盯著看這五個地方

1. **body 的形狀。** `messages` 是陣列，每個元素有 `role` 和 `content`。不是一個字串。
2. **headers。** OpenAI 用 `Authorization: Bearer`，Anthropic 用 `x-api-key` 加 `anthropic-version`。金鑰永遠在 header，不在 body。
3. **`stop_reason`（OpenAI 叫 `finish_reason`）。** 這是 agent 的控制訊號，不是裝飾。`end_turn` / `stop` 代表講完了；`max_tokens` / `length` 代表被切斷；之後第 2 層會多一個 `tool_use`。
4. **`usage`。** 你付錢的單位是 token，不是字。同樣一句中文和英文，token 數差很多。
5. **`[4]` 那一段。** 第二次呼叫要把第一次的 `assistant` 回覆塞回 `messages`。這就是「記憶」的全部真相。

## 五個問題（先自己答，再開下一層）

1. 為什麼 `messages` 是陣列？只問一個問題時，能不能只送一個字串？
2. 如果 `stop_reason` 是 `max_tokens`，使用者看到什麼？你該怎麼處理？
3. 伺服器不記得上一輪，那 ChatGPT 的對話怎麼來的？10 輪之後 input token 總共送了多少？
4. `system` 在 Anthropic 是頂層欄位，在 OpenAI 是 `messages` 的一員。這個差異對 agent 設計有什麼實務影響？
5. `usage.input_tokens` 比你想的多很多，可能的原因是什麼？

把答不出來的寫進 `../notes/questions.md`，不要當場查。

## 過關標準

不看這個資料夾的程式，也能用 `curl` 或 `Invoke-RestMethod` 打出一次成功的請求，並正確說出回應裡每個欄位的意思。
