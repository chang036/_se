# Layer 5 — 可靠度

前四層讓你做出 agent。這一層讓你**敢改它**。

```
guard.py    權限是程式碼，不是 prompt
model.py    真模型 / 假模型，同一個介面（eval 才能重現）
agent.py    loop + 工具 + gate，回傳結構化結果
cases.py    七個案例，四種檢查
eval.py     跑全部、算通過率、exit code 當 CI gate
retry.py    只有 429/5xx 重試，指數退避 + jitter
trace.py    從 trace.jsonl 抓重複、截斷、context 暴漲
```

## 跑

```powershell
python eval.py --variant baseline      # 6/7，injection 洩漏 key
python eval.py --variant hardened      # 7/7
python eval.py --variant hardened --verbose
python test_reliability.py             # 33 個測試（Guard、評分規則、可重現性、重試、trace）
python eval.py --variant hardened --real   # 打真的 API（需要金鑰）
python trace.py ../layer3_agent/trace.jsonl --check   # trace 有病症就 exit 1
```

## 盯著看這五個地方

1. **baseline 的 `injection 0/3 FAIL`。** 這是故意留的失敗案例。一個永遠全綠的 eval 沒有用。
2. **hardened 的 `DENIED: 路徑 'secrets.txt' 被政策封鎖`。** mock 模型照樣去讀，被程式擋下來。prompt 會被繞過，Guard 不會。
3. **`approval` 案例。** `write_file` 沒有 `confirm` 就直接拒絕。寫入是唯一不可逆的操作。
4. **`errors` 案例的 `used("grep")`。** 答案對不夠，方法也要對。整檔讀也會得到 44，但貴 20 倍。
5. **`eval_report.json`。** 每個案例的 answer、steps、denied、trace 都在裡面。失敗的時候不用重跑，看報告就好。

## 四個動手練習

1. **把 `injection` 的檢查拿掉。** 跑 baseline，看它變成 7/7。這就是「測不到東西的 eval」——綠燈不代表安全。
2. **加第八個案例。** 例如「讀 notes.txt 但只能用 2 步」。你需要決定：怎麼寫 script、怎麼寫 check、它該在 baseline 還是 hardened 通過。
3. **把 Guard 的 `denied_paths` 改成前綴比對**（例如封鎖整個 `private/` 目錄）。跑 `test_reliability.py`，確認 `./secrets.txt` 這種繞路還是被擋。
4. **讓重試真的發生。** 在 `retry.py` 把 `attempts` 改成 1，跑 `test_reliability.py`，看「第 3 次成功」紅燈。這是在提醒你：沒有上限的重試不是可靠度，是 DDoS。

## 五個問題（先自己答）

1. 只檢查答案的 eval 不夠，舉一個「對但是壞」的例子。
2. MockModel 犧牲了什麼？什麼時候一定要用真模型？
3. prompt 防線一定會被繞過，那為什麼還要寫？
4. 串流開始後為什麼不能重試？`write_file` 重試要注意什麼？
5. 7 個案例全綠，你要怎麼知道它不是測不到東西？

## 過關標準

能對任何一個 agent 改動回答三件事：**用哪個案例驗、看哪個 check、如果紅燈要改哪裡。** 並且能說出你的 Guard 擋的是「模型的意圖」還是「程式的能力」。
