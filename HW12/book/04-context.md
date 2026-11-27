# 第 4 章：歷史的重量

> 對應 `layer4_context/`。這一層沒有一個新概念，只有一個舊問題的帳單。

## 平方不是理論，是帳單

跑 `--strategy none`：

```
step 1  context:    30 tokens
step 2  context: 3,050 tokens
step 3  context: 6,108 tokens
step 4  需要 9,062 tokens，預算 9,000   ← 爆掉
```

六步跑完的話，你總共送出 `28,003` 個 input token，但歷史本身只有 `15,187`。**你付了將近兩倍的錢，重送同一批內容。**

這不是浪費，這是無狀態 API 的定義。每一次呼叫，模型都是第一次看到你的對話。

## 為什麼不能只切 messages

最直覺的省法：`messages = messages[-6:]`。然後你會拿到 400。

```
Anthropic: messages.1.content.0.tool_result: 找不到對應的 tool_use
OpenAI:    Invalid parameter: messages with role 'tool' must be a response to a preceding message with 'tool_calls'
```

因為 `tool_use` 和 `tool_result` 是一對的。你切在中間，就留下一張沒有問題的答案卡。

所以丟東西的單位不是「訊息」，是「回合」：

```python
def group_turns(messages):
    groups = []
    for m in messages:
        if groups and is_tool_result(m):
            groups[-1].append(m)     # 黏在前一個 assistant 後面
        else:
            groups.append([m])
    return groups
```

`layer4_context/test_context.py` 裡有一組 `no_orphans()` 測試，專門檢查這件事。丟完之後每一個 `tool_result` 都還找得到它的 `tool_use`。

## 四種策略，其實是一條階梯

| 策略 | 做什麼 | 代價 |
|---|---|---|
| `none` | 什麼都不做 | 撞牆（第 4 步） |
| `mask` | 舊的工具結果換成 `[已省略 11,563 字元：...]` | 幾乎不失憶，最划算 |
| `drop` | 整組丟掉舊回合 | 它會忘記自己做過什麼 |
| `summary` | 舊的壓成一段「我做過 X、處理了 Y 字元」 | 有損，但記得方向 |

它們不是四個選項，是**同一個預算下的四個檔位**。`ContextManager` 的做法是：先遮罩，不夠再丟，再不夠才摘要。

為什麼是這個順序？

- **遮罩最便宜**：結構不動、工具呼叫的歷史還在，只是內容被壓成一行。模型仍然知道「我讀過這個檔案」，只是不記得細節。
- **丟掉會失憶**：它不知道自己做過那件事，可能重做一次（`--strategy drop` 的總 token 反而沒有比較少，就是因為它一直重讀）。
- **摘要要再花一次模型呼叫**：真實系統裡，摘要本身也是 token。而且摘要會說謊——它壓縮的是「你以為重要的東西」。

## 最好的策略：不要放進來

跑這個：

```powershell
python main.py --mock --scenario grep --strategy none
```

```
[context] 30 tokens
[呼叫] grep({"path": "big_log.txt", "pattern": "ERROR"})
[結果] 1,579 字元
...
送出的 input tokens 總計：1,256
```

同樣的問題、同樣的答案，`1,256` vs `28,003`。**22 倍。**

差別不在策略，在**它根本沒有把 69KB 讀進來**。

這是一個很深的設計原則：

> **最好的 context 管理，是不要讓它進 context。**

先搜尋再讀取（`grep` → `read_file(offset, limit)`），比任何壓縮策略都有效。這也是 RAG 的本質——只是檢索的來源從向量資料庫換成了檔案系統。

所以 `read_file` 的 schema 裡有 `offset` / `limit`，而且 description 直接寫「不要一次讀完整個大檔案」。這不是在防呆，是在**用 schema 引導行為**。

## 記憶有三層

真實的 agent 不是只有 context 這一塊記憶：

| 層 | 存在哪 | 速度 | 容量 | 誰看得到 |
|---|---|---|---|---|
| hot | context window | 最快 | 最小（幾萬 token） | 模型直接看得到 |
| warm | scratchpad 檔案（TODO、筆記） | 中 | 大 | 要用工具讀 |
| cold | 檔案系統 / 向量庫 / 資料庫 | 慢 | 幾乎無限 | 要用工具查 |

Claude Code 這類工具的常見做法：把計畫寫進一個 `TODO.md`，context 裡只留「我有一份計畫在 TODO.md」。模型要看細節時再讀。**這就是把 warm 層當成 context 的擴充。**

你在 layer 3 的 `trace.jsonl` 其實已經是 cold 層的雛形了。

## 什麼絕對不能丟

1. **第一個 user 訊息。** 那是「為什麼我在這裡」。丟掉它，agent 會開始做一些相關但沒意義的事——這是 context rot 最典型的症狀。
2. **最近的回合。** 那是「我剛剛在做什麼」。
3. **系統指令。** 那是「我是誰」。

`mask` / `drop` / `summary` 三個策略都保留了 `groups[0]`，這不是巧合。

## Context rot：不只省錢，也變聰明

就算沒爆，context 太長也會讓模型變差。研究上叫 **lost in the middle**：模型對 context 開頭和結尾的注意力，明顯高於中間。

所以「壓縮 context」有兩個理由，而且方向一致：

- 省錢（token 是錢）
- **變準**（中間的資訊本來就容易被忽略）

換句話說，一個 50 步的 agent 如果沒有 context 管理，它不只是貴，它會**越來越笨**。

## 五個問題

1. 為什麼 `messages[-6:]` 會讓 API 回 400？正確的丟法是什麼？
2. `mask` 和 `drop` 都省 token，差別在哪？什麼情況下 `drop` 反而更貴？
3. 為什麼 `grep` + 分段讀，比「讀進來再壓縮」好這麼多？
4. 第一個 user 訊息為什麼不能丟？
5. context 太長會讓模型變笨——這件事對「要不要做 RAG」有什麼影響？

## 下一層

可靠度。你現在有一個會跑、會省、會停的 agent。但你要怎麼知道**改了一個 prompt 之後，它是變好還是變差**？答案是 eval 和 trace，而 `trace.jsonl` 已經在等你了。
