# Layer 2 — Tool use

這一層只做一件事：讓模型**要求**你做事。

重點不是你會用工具，是你親眼看到「它沒有執行任何東西」——它只輸出一段 JSON。

## 跑

```powershell
python main.py --mock                    # 模型是假的，工具是真的會跑
python main.py --mock --raw              # 看工具參數被切成碎片
python main.py --mock --show-body        # 看第 2 輪的 messages 長什麼樣
python test_tools.py                     # 工具的單元測試（不需要模型）
python fragments.py                      # 附餐：參數碎片，跳脫字元被切開會怎樣
```

## 盯著看這五個地方

1. **`stop_reason = tool_calls`（Anthropic 是 `tool_use`）。** 這不是「講完了」，是「我講到一半，需要你去做事」。第 3 層的迴圈就是靠它決定要不要再跑一輪。
2. **`--raw` 的參數碎片。** `'{"time'` + `'zone": "Asia/Taipei"}'`。你要拼完才能 `json.loads`。
3. **`[執行]` 那一段。** 這裡是**你的程式**在跑，不是模型。`now` 讀的是你真實的系統時鐘。
4. **`--show-body` 的第 2 輪 messages。** 你會看到 `assistant`（帶 `tool_calls`）→ `tool`（帶結果）→ 然後才輪到模型回答。順序不能換。
5. **`test_tools.py` 的「擋掉程式碼注入」。** 模型給的參數是不可信輸入。這行測試比整個 demo 重要。

## 三個動手練習

1. **把 JSON 弄壞。** 在 `mock_turn1` 裡把 `'{"time'` 改成 `'{"time'`（拿掉結尾的 `}`）。看它怎麼回 `ERROR: 參數不是合法 JSON`，然後第 2 輪照樣完成。這就是「錯誤是 observation」。
2. **加第三個工具。** 例如 `word_count(text)`。只加 schema 和函式，不改其他任何地方——如果你需要改流程，代表你的抽象有問題。
3. **讓它呼叫兩個工具。** 在 mock 裡加第二個 `tool_calls`（`index: 1`），觀察兩個 `tool_result` 怎麼一起回去。

## 五個問題（先自己答）

1. 模型說「呼叫 now」時，實際發生什麼？誰執行了函式？
2. 為什麼要把 assistant 的 `tool_use` 放回歷史？少放會怎樣？
3. schema 的 `description` 為什麼會影響模型選哪個工具？
4. 參數 JSON 不合法時，該 crash 還是回錯誤給模型？
5. 如果 `calc` 用 `eval` 實作，最糟會怎樣？

## 過關標準

不看程式，能畫出「schema → tool_use → 執行 → tool_result → 第二輪」的順序圖，並能說出 OpenAI 和 Anthropic 在「回報結果」這一步的差異（一個是 `role: tool`，一個是塞進 user message 的 `tool_result`）。
