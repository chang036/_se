# Layer 3 — Agent loop

這一層把「一輪」包成 `while`，加上三個煞車。

跑完你會得到一個東西：`agent = LLM + loop + tools + 停止條件`。後面三層都只是規模問題。

## 跑

```powershell
python main.py --mock                       # 兩步：讀檔 → 回答
python main.py --mock --scenario retry      # 讀錯檔 → 看錯誤 → 自己換檔名
python main.py --mock --scenario stuck      # 卡住 → 重複偵測把它攔下來
python main.py --mock --scenario stuck --max-steps 2   # 撞步數上限
python test_sandbox.py                      # 沙箱測試：工具會不會被騙
```

## 盯著看這五個地方

1. **`step 1` / `step 2` 的 `stop_reason`。** `tool_calls` 代表「還沒完，繼續」，`stop` 才是結束。你的 `while` 就是靠它決定要不要再跑。
2. **`--scenario retry` 的第 1 步。** 錯誤訊息裡有「sandbox 裡有：changelog.md, notes.txt」，所以第 2 步它換對了檔名。**錯誤訊息的品質 = 自我修正的能力。**
3. **`--scenario stuck` 的第 3 次呼叫。** 被攔下來了。注意它是比對「正規化後的參數」，換鍵的順序不算換方法。
4. **`[context]` 那一行。** `223 → 628 → 1,033`。三步就翻了三倍，因為每一步都重送整包歷史。
5. **`trace.jsonl`。** 每一步都留了 stop_reason、參數、結果、耗時。agent 的 bug 幾乎都是「第三步做了一個奇怪的決定」，沒軌跡就只能重跑猜。

## 三個動手練習

1. **拿掉 repeat guard。** 跑 `--scenario stuck`，看它跑滿 8 步。數一下 context 變成多少字元，再想想如果 `max_steps` 是 100。
2. **改壞錯誤訊息。** 把 `FileNotFoundError` 那句改成 `ERROR: not found`，跑 `--scenario retry`。模型（劇本）還是會換檔名，但想想真的模型會怎樣——它沒有任何線索。
3. **加一個煞車。** 例如「總耗時超過 30 秒就停」。你需要決定：在哪裡檢查、停下來時要回什麼給使用者。

## 五個問題（先自己答）

1. 為什麼看 `stop_reason` 而不是「有沒有文字」？`max_tokens` 結尾會怎樣？
2. 重複偵測為什麼要正規化參數？
3. 20 步之後 input token 大約是第一步的幾倍？
4. 錯誤訊息詳細與否，對 agent 行為有什麼具體影響？
5. `read_file` 沒有 sandbox 的話，最糟會怎樣？防線該放哪？

## 過關標準

能不看程式說出「一個 agent 什麼時候會停」，並且指出三種停止條件各自防止的是哪一種失敗。然後能解釋：為什麼 `read_file` 的 sandbox 要放在工具裡，而不是寫在 prompt 裡。
