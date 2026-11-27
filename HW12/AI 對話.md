# 從零到一：LLM API 到 AI Agent 架構實戰全書

---

## 前言：從「對話框」到「行動者」的典範轉移

大型語言模型（LLM）剛問世時，人們主要把它當作「超級問答機」：輸入一段文字（Prompt），它吐出一段文字（Completion）。但純粹的文字生成有個致命限制——**它被困在自己的權重與訓練資料裡**。它不知道今天幾點、無法讀取你的資料庫、不能幫你發送郵件，也無法驗證自己寫的程式碼能不能跑。

**AI Agent（人工智慧代理人）** 的誕生，正是為了解決這個問題。

如果把 LLM 比喻為「大腦」，那麼 Agent 就是替這顆大腦裝上**眼睛（感知與檢索）**、**雙手（工具調用）**、**筆記本（記憶系統）**與**大腦皮層的執行控制迴路（規劃與反思）**。

本書將不依賴任何黑盒框架（如 LangChain 或 CrewAI），帶你用最純粹的 Python 與原生 LLM API，一步步親手拼裝出一個具備完整思考與行動能力的 AI Agent。

---

## 第一部：基石篇 —— 深入理解 LLM API 的運作本質

在建構 Agent 之前，必須先打破「模型有記憶」的錯覺。所有的 LLM API 本質上都是無狀態（Stateless）的函數：$Output = f(Input)$。

### 第 1 章：無狀態的本質與訊息陣列（Messages Array）

每次呼叫 API，伺服器都不記得你上一秒說過什麼。所謂的「多輪對話」，其實是客戶端（你的程式）在每次請求時，把**從頭到尾的完整對話紀錄**打包成一個陣列（List）重新傳給模型。

```python
import os
from openai import OpenAI

client = OpenAI(api_key=os.environ.get("OPENAI_API_KEY"))

# 這就是 Agent 最原始的「短期記憶」載體
conversation_history = [
    {"role": "system", "content": "你是一個嚴謹的系統架構師。"},
    {"role": "user", "content": "什麼是無狀態服務？"},
]

response = client.chat.completions.create(
    model="gpt-4o",
    messages=conversation_history,
    temperature=0.2,  # Agent 開發通常需要低溫度以確保穩定性與指令遵循
)

assistant_reply = response.choices[0].message.content
# 必須手動將模型的回覆塞回歷史紀錄，下一輪模型才會「記得」
conversation_history.append({"role": "assistant", "content": assistant_reply})

```

### 第 2 章：結構化輸出（Structured Outputs）的決定性作用

Agent 的本質是「LLM 與傳統軟體系統的協作」。傳統程式碼（Python/Go/TypeScript）看不懂「我覺得你應該去查一下天氣」這種自然語言，程式碼只認得 `{"action": "get_weather", "city": "Taipei"}` 這樣的 **JSON**。

早期開發者靠寫冗長的 Prompt 拜託模型「請只輸出 JSON，不要加 Markdown 標記」，但這在生產環境極易崩潰。現代 LLM API 透過 **Constrained Decoding（受限解碼）** 技術，在 Token 生成階段直接遮蔽不符合 JSON Schema 的機率分佈，保證 100% 輸出合法的結構化資料。

```python
from pydantic import BaseModel


# 定義期望的資料結構
class IntentClassification(BaseModel):
    intent: str
    requires_external_tool: bool
    confidence: float


response = client.beta.chat.completions.parse(
    model="gpt-4o",
    messages=[{"role": "user", "content": "幫我訂明天飛東京的機票"}],
    response_format=IntentClassification,
)

result = response.choices[0].message.parsed
print(
    f"意圖: {result.intent}, 需要工具: {result.requires_external_tool}"
)  # 絕對型別安全

```

---

## 第二部：賦能篇 —— 讓 LLM 長出雙手（Tool Use / Function Calling）

這是從「聊天機器人」跨越到「Agent」的最關鍵一步。

### 第 3 章：Function Calling 的底層通訊協定

很多人誤以為是「OpenAI 的伺服器幫你執行了 Python 函數」。**完全錯誤。**

Function Calling 的真實流程是一場**三方接力賽**：

1. **宣告（Declaration）：** 你在 API 請求中附上 `tools` 參數，用 JSON Schema 描述你有哪些函數、它們的功能是什麼、需要什麼參數。
2. **決策（Decision）：** 模型閱讀問題後，發現自己無法直接回答，於是**不輸出文字**，而是輸出一個特殊的結構化物件 `tool_calls`，裡面寫著：「請幫我呼叫 `get_stock_price`，參數是 `{"ticker": "TSMC"}`」。
3. **執行與回填（Execution & Feedback）：** 你的本地程式攔截這個請求，**在你的伺服器上實際執行**該 Python 函數，拿到結果（例如 `"1050 TWD"`），再把這個結果包裝成 `role: "tool"` 的訊息，連同先前的對話紀錄再次發送給 LLM。
4. **總結（Synthesis）：** LLM 看到工具回傳的真實數據，生成最終人類可讀的答案。

```python
import json


# 1. 本地真實執行的函數
def get_weather(location: str, unit: str = "celsius") -> str:
    # 實務上這裡會呼叫第三方氣象 API
    mock_db = {"Taipei": "26°C, 多雲", "Kaohsiung": "31°C, 晴朗"}
    return mock_db.get(location, "查無此城市資料")


# 2. 給 LLM 看的「工具說明書」(JSON Schema)
tools_schema = [{
    "type": "function",
    "function": {
        "name": "get_weather",
        "description": "查詢指定城市的即時天氣狀況。當用戶詢問天氣時必須使用。",
        "parameters": {
            "type": "object",
            "properties": {
                "location": {
                    "type": "string",
                    "description": "城市英文名稱，例如 Taipei, Kaohsiung",
                },
                "unit": {"type": "string", "enum": ["celsius", "fahrenheit"]},
            },
            "required": ["location"],
        },
    },
}]

```

### 第 4 章：工具設計的工程藝術（Tool Engineering）

Agent 表現不好，80% 的原因不是模型不夠聰明，而是**工具定義寫得太爛**。

* **Description 即是 Prompt：** 模型完全依賴 `description` 來決定何時用、怎麼用這個工具。必須寫清楚邊界條件（例如：「此工具僅能查詢過去 30 天的訂單，超過 30 天請使用 `archive_search`」）。
* **錯誤訊息要給模型看，而不是給人類看：** 當工具執行失敗（如 SQL 語法錯誤或檔案不存在），不要直接讓程式 `raise Exception` 崩潰。應該捕捉異常並回傳給 LLM：`Error: File 'data.csv' not found. Available files in directory: ['sales_2026.csv']`。聰明的模型看到這個錯誤，下一輪就會自動修正參數重試！

---

## 第三部：核心引擎篇 —— Agent 的執行迴路（The Agent Loop）

把「對話歷史」與「工具調用」放進一個 `while` 迴圈，一個真正的 Autonomous Agent（自主代理人）就誕生了。

### 第 5 章：ReAct 模式（Reason + Act）與控制迴路

2022 年發表的 **ReAct 論文** 奠定了現代 Agent 的核心骨架：**思考（Thought） $\rightarrow$ 行動（Action） $\rightarrow$ 觀察（Observation）** 的循環，直到模型認為已經收集到足夠資訊，決定不再呼叫工具，而是直接輸出最終答案。

```
[用戶輸入] 
    │
    ▼
┌───────────────────────────────┐
│       LLM 進行推理 (Think)     │◄──────────────┐
└───────────────┬───────────────┘               │
                │                               │
       需要呼叫工具嗎？                          │
        ├── 否 ──► [輸出最終答案給用戶]           │
        │                                       │
        └── 是 ──► [解析 tool_calls]            │
                        │                       │
                        ▼                       │
                [本地執行對應函數]               │
                        │                       │
                        ▼                       │
          [將執行結果寫入 Observation] ──────────┘

```

### 第 6 章：從零手寫一個完整可運行的 Agent 核心

以下是一段不到 60 行的純 Python 程式碼，它包含了一個生產級 Agent 最核心的心臟：

```python
def run_agent(user_prompt: str, max_steps: int = 10):
    messages = [
        {
            "role": "system",
            "content": "你是一個能解決問題的助手。善用工具獲取資訊，不要憑空猜測。",
        },
        {"role": "user", "content": user_prompt},
    ]

    # 註冊可用工具的映射表
    available_functions = {"get_weather": get_weather}

    # Agent 核心控制迴路 (設定 max_steps 防止無窮迴圈燒光預算)
    for step in range(max_steps):
        print(f"\n--- [思考輪次 {step + 1}] ---")

        response = client.chat.completions.create(
            model="gpt-4o",
            messages=messages,
            tools=tools_schema,
            tool_choice="auto",
        )

        response_message = response.choices[0].message
        # 務必將模型的思考與工具請求加入歷史紀錄
        messages.append(response_message)

        # 終止條件：模型沒有要求呼叫任何工具，代表它準備好回答了
        if not response_message.tool_calls:
            print("✅ Agent 完成任務")
            return response_message.content

        # 執行模型要求的所有工具（現代模型支援 Parallel Tool Calling，一次可能呼叫多個）
        for tool_call in response_message.tool_calls:
            func_name = tool_call.function.name
            func_args = json.loads(tool_call.function.arguments)

            print(f"🔧 執行工具: {func_name}({func_args})")

            function_to_call = available_functions.get(func_name)
            try:
                tool_result = function_to_call(**func_args)
            except Exception as e:
                tool_result = f"執行失敗: {str(e)}"

            print(f"👀 觀察結果: {tool_result}")

            # 將工具執行結果以 role="tool" 塞回上下文，供下一輪推理使用
            messages.append({
                "tool_call_id": tool_call.id,
                "role": "tool",
                "name": func_name,
                "content": str(tool_result),
            })

    return "⚠️ 達到最大執行步數限制，任務強制終止。"


# 測試執行：這個問題需要查詢兩個城市並做比較，Agent 會自動拆解步驟
final_answer = run_agent("幫我比較台北跟高雄現在哪裡比較熱？")
print("\n最終回覆：\n", final_answer)

```

---

## 第四部：進階架構篇 —— 記憶、規劃與反思

當任務變得複雜（例如「幫我分析這份 500 頁財報並寫一份投資建議書」），單純的 ReAct 迴圈會遇到三大瓶頸：**Context Window（上下文視窗）爆滿、任務迷失方向、以及錯誤累積**。

### 第 7 章：雙層記憶系統（Memory Architecture）

| 記憶類型 | 技術實現 | 解決的問題 |
| --- | --- | --- |
| **工作記憶 (Short-term)** | `messages` 陣列 + 滑動視窗 / 摘要壓縮 (Summarization) | 維持當前任務的連貫性，防止 Token 超限與注意力渙散（Lost in the Middle）。 |
| **長期記憶 (Long-term)** | 向量資料庫 (Vector DB) + 關聯式資料庫 + 知識圖譜 | 跨會話記住用戶偏好、歷史成功經驗、海量外部知識（Agentic RAG）。 |

在 **Agentic RAG** 中，檢索不再是死板的「每次問答前固定搜 3 篇文件」，而是把「搜尋知識庫」變成一個 **Tool**，讓 Agent 自己決定關鍵字、自己判斷搜出來的資料夠不夠，不夠就換個關鍵字再搜一次。

### 第 8 章：規劃（Planning）與反思（Reflection）模式

1. **Plan-and-Solve（先規劃後執行）：**
面對複雜專案，先讓一個「規劃者 Prompt」產出結構化的待辦清單（Checklist / DAG 有向無環圖），再交由執行迴路逐一擊破，每完成一步就更新狀態。這能大幅降低模型做到一半忘記初衷的機率。
2. **Reflection / Self-Critique（自我反思）：**
在將結果交給用戶前，引入第二個角色（或同一個模型的不同 Prompt）進行審查。
* *生成器（Actor）：* 寫出一段 Python 爬蟲程式碼。
* *執行器（Sandbox）：* 實際在 Docker 容器裡跑這段程式碼，捕捉報錯。
* *評論家（Critic）：* 根據報錯訊息分析邏輯漏洞，要求生成器重寫。
* 實驗證明，引入 Reflection 迴圈後，GPT-3.5 級別的模型在寫程式任務上的表現甚至能超越單次輸出的 GPT-4。



---

## 第五部：多代理人協作與生產環境工程（Production Engineering）

當單一 Agent 需要塞入 50 個工具與 5000 字的 System Prompt 時，模型的指令遵循能力會急劇下降。這時就需要拆解架構。

### 第 9 章：Multi-Agent（多代理人）設計模式

不要為了炫技而用 Multi-Agent，只有在**職責邊界清晰**或**需要隔離上下文**時才拆分：

* **路由模式（Router / Triage）：** 一個輕量級分流 Agent 判斷用戶意圖，將對話轉交給「客服專員」、「技術支援」或「退款專員」。
* **主管與工作者模式（Supervisor / Orchestrator-Workers）：** 主管 Agent 負責拆解任務並分派給「研究員 Agent」、「撰稿人 Agent」、「審核員 Agent」，最後彙整成果。每個 Worker 擁有乾淨、獨立的 Context Window，互不干擾。

### 第 10 章：從 Demo 走向 Production 的護欄（Guardrails）

玩具級 Agent 與企業級 Agent 的差別在於**可控性**與**可觀測性**：

1. **Human-in-the-Loop（人機協同中斷點）：** 對於不可逆的高風險工具（如 `delete_database`、`send_email_to_all`、`execute_payment`），在執行工具前必須暫停迴圈，彈出確認視窗等待人類點擊「核准」。
2. **模型路由（Model Routing）：** 簡單的意圖分類與資料提取使用小模型（如 GPT-4o-mini / Claude Haiku / 本地部署模型），延遲低且成本僅為旗艦模型的 1/20；只有最核心的複雜推理才呼叫旗艦模型。
3. **全鏈路追蹤（Tracing & Observability）：** Agent 的行為是非決定性的（Non-deterministic）。必須記錄每一次執行中每一輪的 `messages`、消耗的 Token 數、工具延遲與狀態碼，才能在出錯時精準重現現場。

---

## 結語：Agent 開發者的核心思維

建構 AI Agent 不是在寫傳統的「確定性邏輯（If-Else）」，而是在設計一個「受控的機率系統」。

* **把 LLM 當作 CPU：** 它負責理解語意、做邏輯路由與推理決策。
* **把 Context Window 當作 RAM：** 空間有限且昂貴，只放當下最精準、最相關的資訊。
* **把 Tools 與資料庫當作硬碟與 I/O 介面：** 所有確定性的計算、資料查詢與外部互動，一律交給傳統程式碼完成。

當你掌握了這套架構思維，無論未來底層模型如何迭代更新，你都能親手打造出真正能替人類解決複雜問題的數位勞動力。
