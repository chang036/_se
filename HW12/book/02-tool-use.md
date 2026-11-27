# 第 2 章：它沒有做事，它只是要求你做事

> 對應 `layer2_tools/`。這是整個系列最重要的一次認知轉換。

## 分界線在哪裡

Layer 1 為止，模型的輸出是**給人看的文字**。你可以把它印出來，故事就結束了。

Layer 2 開始，模型的輸出多了一種：**給程式看的意圖**。

```json
{"type": "tool_use", "id": "toolu_01", "name": "now", "input": {"timezone": "Asia/Taipei"}}
```

注意這裡沒有任何「執行」。模型沒有讀你的時鐘、沒有開你的檔案、沒有連你的資料庫。**它只是輸出了一段結構化的 JSON，說「請幫我呼叫 now，參數是這樣」。**

真正跑函式的是你。

這句話聽起來像常識，但它是整個 agent 領域最常被誤解的一點。所謂「AI 會用工具」，精確的說法是：

> **模型學會了在什麼情況下，輸出什麼形狀的請求；而你的程式負責把請求變成動作。**

分界線不是「模型變聰明了」，是「輸出格式變了」。

## 三個角色

一次 tool use 有三個東西在循環，缺一個都不成立：

| 角色 | 誰產生 | 作用 |
|---|---|---|
| **schema** | 你 | 告訴模型「有哪些工具、參數長什麼樣」 |
| **tool_use** | 模型 | 「我要呼叫這個，參數是這個」 |
| **tool_result** | 你 | 「執行結果是這個」 |

`schema` 不是驗證機制，是 **prompt 的一部分**。它會被序列化進 request，佔 token，而且模型的選擇完全取決於你怎麼寫 `description`。

這是很多人的第一個坑：把 schema 當成 API 文件寫給人看。

```python
# 給人看的寫法
"description": "取得現在時間"

# 給模型看的寫法
"description": "取得現在時間。當使用者問到『現在幾點』、『今天幾號』、"
               "或需要判斷時間先後時使用。不確定時區就用 Asia/Taipei。"
```

第二種會讓模型在「現在幾點」時毫不猶豫地選對工具。第一種它可能會開始瞎猜，或者干脆自己編一個時間給你。

`enum`、`required`、參數的 `description` 都一樣：**它們是給模型的提示，不是給你程式的保險。** 保險要自己寫（見下面「不可信輸入」）。

## 兩個 provider，兩種形狀

同樣一件事，兩家的 wire format 完全不一樣。這是以後你寫 provider adapter 的原因。

| | OpenAI | Anthropic |
|---|---|---|
| 工具定義 | `{"type":"function","function":{...}}` | `{"name","description","input_schema"}` |
| 模型要求呼叫 | `message.tool_calls[]` | `content[]` 裡的 `tool_use` block |
| 你回報結果 | `{"role":"tool","tool_call_id":...}` | `{"type":"tool_result","tool_use_id":...}`（放在 **user** message 裡） |
| 結束訊號 | `finish_reason: "tool_calls"` | `stop_reason: "tool_use"` |

看起來只是欄位名稱不同，但有一個地方會讓你卡很久：

**你必須把模型自己的 `tool_use` 原樣放回對話歷史，然後才放 `tool_result`。**

OpenAI 的 `assistant` message 要帶 `tool_calls`；Anthropic 的 `assistant` message 要帶 `tool_use` block（`input` 是**已解析的物件**，不是字串）。少這一步，你會拿到 400，訊息大概是「tool_result 沒有對應的 tool_use」。

為什麼要這樣設計？因為模型是無狀態的。它下一輪要看到「我剛剛說過什麼」，才有辦法理解「這個結果是回覆哪個請求」。**tool_result 不是獨立的事實，它是掛在 tool_use 上的回答。**

## 參數是碎片

Layer 1 埋的伏筆在這裡兌現。

串流模式下，工具參數不是一次來的：

```
[參數碎片 01] '{"time'
[參數碎片 02] 'zone": "Asia/Taipei"}'
```

Anthropic 叫它 `input_json_delta`，OpenAI 是 `tool_calls[].function.arguments` 的累積。你要自己把它們接起來，**等 `content_block_stop` 或 `finish_reason` 之後才能 `json.loads`。**

而且它可能根本不合法。模型有時候會吐出 `{"expression": "1 + 1"`（少一個 `}`），有時候會把數字包成字串。你如果讓 `json.loads` 的例外往上拋，整個 agent 就掛了。

正確做法是：**把錯誤變成 observation 回給模型。**

```
ERROR: 參數不是合法 JSON（Expecting ',' delimiter: line 1 column 23）
你送的是：'{"expression": "1 + 1"'
```

模型看到這個，下一輪通常會自己修好。這不是容錯，這是 agent 的核心機制：**錯誤是對話的一部分，不是程式的結束。**

## 不可信輸入

模型的參數是**不可信輸入**。這句話要當成安全原則，不是比喻。

如果 `calc` 是用 `eval(expression)` 實作的，那麼一句 `__import__('os').system('rm -rf ~')` 就能讓你的 agent 變成遠端執行工具。模型不是惡意的，但它會被 prompt injection 操控，也會自己幻覺出奇怪的參數。

所以這一層的 `calc` 用 `ast` 走訪，只允許數字和五個運算子。`test_tools.py` 裡有兩個測試專門打這個：

```
ok   擋掉程式碼注入
ok   擋掉屬性存取
```

真實世界的工具是 shell、檔案、HTTP、資料庫。那裡的風險放大一萬倍。這條線在第 5 層會變成「權限」和「人類核可」，但種子現在就要種下：**schema 是給模型的建議，驗證是你的責任。**

## 為什麼要單獨測工具

`test_tools.py` 不需要模型、不需要網路、不需要金鑰。這不是為了跑得快，是為了**分開兩種 bug**：

- 模型選錯工具 → 改 `description`、改 prompt
- 工具本身壞掉 → 改程式

混在一起測，你會一直在錯的地方修東西。而且工具的測試是確定性的，可以放進 CI；模型的輸出不是。

## 你離 agent 只差一個 while

這一層是**一輪**：問 → 工具 → 答。

但真實情況是：模型要兩個工具、工具結果讓它想再查一次、第一個工具失敗它想換方法。這些都是「再一輪」。

你現在的程式碼裡，第 2 輪之後就 `return 0` 了。把它改成 `while`，加上最大步數，就是 Layer 3。

## 五個問題

1. 模型說「呼叫 now」的時候，實際上發生了什麼？誰執行了函式？
2. 為什麼一定要把 assistant 的 `tool_use` 放回歷史？少放會怎樣？
3. schema 的 `description` 為什麼會影響模型選哪個工具？它佔 token 嗎？
4. 模型吐出不合法的參數 JSON，你該讓程式 crash，還是回一段錯誤給它？為什麼？
5. 如果 `calc` 用 `eval` 實作，最糟的情況是什麼？你會怎麼擋？

## 下一層

Agent loop。你會把這一輪包進 `while`，加上「最多幾步」和「什麼時候停」，然後發現一個新的問題：**它會一直想再試一次，而你的 context 正在爆。**
