# Layer 1 — Streaming（SSE）

這一層只做一件事：把「等它全部想完」改成「它想到哪，你看到哪」。

副產品是你會親手寫一次 SSE parser，然後永遠知道為什麼它不能只有三行。

## 跑

```powershell
python main.py --mock                      # 看它一個字一個字擠出來
python main.py --mock --raw                # 連 chunk 邊界都印出來
python main.py --mock --raw --delay 0      # 全速，方便觀察切割
python main.py "用三句話解釋 SSE"            # 真的打 API
```

## 盯著看這五個地方

1. **`[串流開始]` 後面的字是「長」出來的。** 不是一次出現，是一個一個 append。
2. **`--raw` 的 chunk 邊界。** 你會看到 `chunk 001: 1 bytes b'd'`、`chunk 002: 2 bytes b'at'`——`data:` 這個字被切成三段。TCP 不在乎你的訊息邊界。
3. **`TTFT` 和「總時間」的差距。** 這兩個數字就是串流存在的理由。第 0 層的等待 = 總時間；這裡的等待 = TTFT。
4. **`chunk` 數量。** 一百多個 chunk 拼回一句話。你的 parser 只要在其中一個邊界上出錯，就會掉字。
5. **結尾的 `stop_reason`。** 它不在最後一個 chunk 裡（最後是 usage 或 `[DONE]`），這是很多人 parser 寫錯的地方。

## 三個動手練習

1. **弄壞它。** 把 `SSEParser.__init__` 的 `codecs.getincrementaldecoder("utf-8")("replace")` 換成 `None`，`feed` 裡改成 `self._buf += chunk.decode("utf-8")`。跑 `--mock --raw --delay 0`，看它怎麼爆。**看懂這個錯誤，你就永遠不會再寫出這種 parser。**
2. **改讀取大小。** 把 `http_chunks(..., read_size=64)` 改成 `1`，TTFT 會變好還是變差？為什麼？
3. **拿掉 `stream_options`。** 在 `build_body` 裡刪掉那一行，跑真的 API，看 `output tokens` 那一行變成什麼。這是「串流會藏東西」的第一個證據。

## 五個問題（先自己答）

1. 串流讓總時間變短了嗎？如果沒有，為什麼體感差這麼多？
2. 為什麼 `chunk.decode("utf-8")` 會爆，incremental decoder 不會？
3. `data: [DONE]` 為什麼不能 `json.loads`？
4. 串流模式下 `usage` 為什麼常常是空的？
5. HTTP 200 之後才發生的錯誤，程式要怎麼知道？

## 過關標準

在紙上（或白紙程式）畫出 `bytes → 字元 → 行 → 事件` 的四層轉換，並能解釋每一層如果拿掉，會出現什麼症狀。然後不看這個資料夾，寫出一個能處理跨 chunk 中文的 SSE parser。
