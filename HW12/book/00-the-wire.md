# 第 0 章：全部的起點是一個 POST

> 這一章對應 `layer0_http/`。讀完、跑完，你應該能在白紙上畫出一次呼叫的完整路徑。

## 先把神祕感拆掉

大部分人第一次用 LLM API 是這樣的：`pip install openai`，然後

```python
client.chat.completions.create(model="...", messages=[...])
```

它會回一段文字。於是腦中留下一個印象：**有一個叫「AI」的東西在遠端思考，SDK 把問題送過去，答案送回來。**

這個印象不能說錯，但它把三件很重要的事藏起來了：請求長什麼樣、答案的邊界在哪裡、以及「對話」其實不存在。

## 一次呼叫，兩個世界

你這邊發生的事：

```
Python dict
  → json.dumps()            # 變成字串
  → .encode("utf-8")        # 變成 bytes
  → HTTPS POST              # 送到 /v1/messages 或 /v1/chat/completions
  → 等
  → response.read()         # bytes
  → .decode("utf-8")        # 字串
  → json.loads()            # dict
```

伺服器那邊發生的事（簡化）：

```
你的字串
  → tokenizer：切成 token（不是字、不是字母，是介於兩者之間的單位）
  → 模型：對每個位置算「下一個 token 的機率分布」
  → 取樣：從分布裡挑一個（temperature 在這裡起作用）
  → 把挑到的 token 接回去，重複一次
  → detokenizer：把 token 接回人類看的字串
```

關鍵在最後一步之前：**伺服器會把整個生成迴圈跑完，才回你一個完整的 JSON。** 所以 `max_tokens` 不是「最多回幾個字」，而是「最多讓它跑幾步」。跑到上限就硬停，句子會斷在半空中，而 `stop_reason` 會誠實地告訴你 `max_tokens`。

這就是為什麼第 1 層要學 streaming：不是為了好玩，是因為「等它跑完才回」在 agent 裡是不可接受的延遲。

## body 裡真正重要的四個欄位

拋開所有選項，一次呼叫只有四個東西在決定結果：

| 欄位 | 它是什麼 | 它不是什麼 |
|---|---|---|
| `model` | 你要哪個權重的模型 | 不是「智慧等級」的抽象刻度 |
| `messages` | 到目前為止的完整對話陣列 | 不是「這次的問題」 |
| `max_tokens` | 生成迴圈最多跑幾步 | 不是字數限制 |
| `system` | 開發者層的指令（Anthropic 放頂層，OpenAI 放 `messages[0]`） | 不是權限控管，只是訓練時的一個位置 |

`role` 也常被誤解。`system` / `user` / `assistant` 不是安全邊界，模型不會因為你寫了 `system` 就真的服從。它們只是模型在訓練時看過的「格式標記」，告訴它「接下來這段文字通常是誰說的、該用什麼語氣接」。真正的權限要在程式這一側做（第 5 層）。

## 沒有記憶，這是全部設計的根源

API 是無狀態的。伺服器不保存你的 `conversation_id`，也不記得你三分鐘前問過什麼。你每次看到的「它記得」，都是因為**你把歷史又送了一次**。

所以「對話」這個功能，本質上是一個資料結構：

```python
messages = []
while True:
    messages.append({"role": "user", "content": input()})
    reply = call_api(messages)          # 每次都送整包
    messages.append({"role": "assistant", "content": reply})
```

這帶來一個不舒服的算術。假設每輪對話增加 500 個 token：

- 第 1 輪送 500，第 2 輪送 1000，第 3 輪送 1500……
- 10 輪之後，你總共送了 `500 × (1+2+…+10) = 27,500` 個 input token
- 但你真正「新增」的內容只有 `5,000` 個

**成本随回合數呈平方成長，而你送的內容有 80% 是重複的。** 這不是 bug，是無狀態設計的必然結果。

第 4 層（context 管理）之所以存在，就是為了處理這個平方。而第 3 層的 agent loop 會讓它更嚴重：agent 一輪可能跑 20 次工具呼叫，每次都要重送整包。

換句話說：**你現在看到的這個「缺點」，就是後面所有 agent 架構的形狀。**

## 為什麼不用 SDK

SDK 是好東西，但它把三件事藏起來，而這三件正好是 agent 出錯時你要看的地方：

1. **body 的實際形狀。** 不同 provider 對 `system`、`tool`、`content` 的擺法都不一樣。用 SDK 你會以為大家都一樣。
2. **錯誤的實際內容。** 401、429、`context_length_exceeded` 都是 JSON body，裡面有 `type` 和 `message`。你的 retry 邏輯要讀的是這些，不是 SDK 包裝後的 exception 字串。
3. **沒有魔法。** 一旦你看過 raw request，就很難再被「AI 好神祕」說服。這對後面除錯非常重要。

所以這一層刻意用 `urllib`，一行 SDK 都不用。等你跑通一次，再用 SDK 就只是打字變快，不是理解變深。

## 這一層你還不知道的事

寫到這裡，我刻意留了幾個洞：

- 為什麼 token 數和你數的字數對不起來？
- `temperature` 和 `top_p` 到底改了什麼？為什麼兩個都設會互相干擾？
- 如果 `messages` 超過模型上限，會發生什麼？錯誤長什麼樣？
- 為什麼 Anthropic 的 `max_tokens` 是必填，OpenAI 卻可以省略？

這些不是這章要回答的，是你下一圈對話要問的。把它們寫進 `notes/questions.md`。

## 五個問題

1. 為什麼 `messages` 是陣列？只問一個問題時，能不能只送一個字串？
2. `stop_reason` 有哪幾種值？如果是 `max_tokens`，使用者體驗會是什麼？你要怎麼處理？
3. 伺服器不記得上一輪。那 ChatGPT 的對話是怎麼做到的？成本怎麼成長？
4. `system` 的位置差異，是設計哲學還是歷史遺跡？對 agent 有什麼實務影響？
5. `usage.input_tokens` 比你預期的多很多，可能的原因有哪些？

## 下一層

Streaming。你會看到同一件事的另一個切面：**答案不是一次來的，是一個 token 一個 token 被「擠」出來的。** 而那個「擠」的過程，會直接決定 agent 的互動品質。
