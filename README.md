# tabbit2api-hehe

> 将 Tabbit 浏览器原生 AI 能力暴露为 OpenAI 兼容 API 的轻量代理。

`tabbit2api-hehe` 通过 Chrome DevTools Protocol (CDP) 注入 Tabbit 浏览器内部 webpack 运行时模块，拦截其聊天引擎，对外提供标准的 `/v1/chat/completions` 接口，支持流式输出、非流式输出和 Tool Calling（函数调用）。

---

## 原理与设计思路

### 核心架构

```
                   ┌─────────────────────────────────┐
                   │        AI Client / OpenCode       │
                   │  (OpenAI-compatible SDK)          │
                   └──────────┬──────────────────────┘
                              │  HTTP POST /v1/chat/completions
                              ▼
                   ┌─────────────────────────────────┐
                   │     tabbit2api-hehe Proxy        │
                   │  (Python HTTP Server :9090)      │
                   │                                  │
                   │  • OpenAI 协议解析                │
                   │  • Tool Calling 注入/解析          │
                   │  • 提示词压缩（20KB 上下文窗口）    │
                   └──────────┬──────────────────────┘
                              │  CDP (ws://127.0.0.1:9222)
                              ▼
                   ┌─────────────────────────────────┐
                   │     Tabbit Browser (Chromium)    │
                   │                                  │
                   │  • webpack 运行时模块注入          │
                   │  • 内部 sendMessage 调用           │
                   │  • 流式读取响应结果                │
                   └─────────────────────────────────┘
```

### 关键设计决策

#### 1. CDP + Webpack 模块注入

不依赖 Tabbit 官方 API 文档，而是通过 Chrome DevTools Protocol 连接到 Tabbit 浏览器实例，动态扫描其 webpack 运行时（`webpackChunk_N_E`）中的内部模块：

- **sendMessage 模块**：Tabbit 前端的核心聊天发送函数，包含 `messageId`、`selectedModels`、`mod` 等特征字段。
- **modes 模块**：包含 `ASK`、`AGENT`、`POWER_AGENT` 等对话模式常量。

通过运行时模块注入（`webpackChunk_N_E.push`），以 JavaScript 直接调用这些内部函数并 await Promise 结果，避开浏览器扩展 API 和网络请求的限制。

#### 2. 模型映射

Tabbit 内部使用专有模型名（如 `LongCat-2.0`、`DeepSeek-V4-Flash`），代理层将其映射为 OpenAI-compatible 的模型 ID：

| 对外 ID | Tabbit 内部名 |
|---|---|
| `tabbit/priority` | 当前优先级链（默认 LongCat-2.0） |
| `deepseek-v4-flash` | `DeepSeek-V4-Flash` |
| `kimi-k2.7-code` | `Kimi-K2.7-Code` |
| `minimax-m3` | `MiniMax-M3` |
| ... | ... |

**优先级回退机制**：当主模型失败时，自动按优先级链逐一尝试后续模型（如 `tabbit/priority` 的链为 `["LongCat-2.0"]`）。

#### 3. 上下文窗口压缩

Tabbit 浏览器前端上下文窗口限制为 **~20KB**（约 18K 字符安全上限）。代理实现了多层渐进式压缩策略：

1. **剥离 XML/HTML 标签**
2. **移除 Markdown 格式标记**（标题、粗体、行内代码、列表符号等）
3. **缩短冗余前缀**（`Description:` → `D:`，`Parameters:` → `P:`）
4. **压缩 JSON 结构中的空白**
5. **折叠多余空白和空行**
6. **截断装饰性分隔线**
7. **极端情况下保留前后 80%/20% 策略截断中间**

#### 4. Tool Calling 支持

通过文本协议实现函数调用能力：

- **注入**：将 tools 定义转为纯文本指令注入 system prompt，指导模型以 `<tool_call>{"name":"...","arguments":{...}}</tool_call>` 格式输出。
- **解析**：正则提取 XML 标签内的 JSON，重构为 OpenAI 标准 `tool_calls` 响应格式。

#### 5. 流式与非流式输出

- **非流式**：等待完整响应后一次返回 JSON。
- **流式（SSE）**：以 20 字符粒度分块输出，兼容 OpenAI 的 `data: [DONE]` 终止协议。

---

## 环境要求

### 测试环境（已验证）

| 组件 | 版本 |
|---|---|
| 操作系统 | Windows 10 |
| Tabbit 浏览器 | 1.3.26 (10103026) |
| Python | 3.14.3 |
| websocket-client | 1.9.0 |

> **注意**：Tabbit 浏览器前端上下文窗口限制约 **20KB**（~18,000 字符安全上限），超出部分会被压缩或截断，可能影响长上下文对话效果。

### 依赖

```bash
pip install websocket-client
```

---

## 快速开始

### 1. 启动 Tabbit 浏览器（带 CDP）

**Windows（推荐使用 .bat）：**

```batch
start_tabbit.bat
```

或使用 PowerShell：

```powershell
.\start_tabbit.ps1
```

脚本会自动完成：
- 检测 Tabbit 安装路径
- 关闭已有 Tabbit 进程
- 以 `--remote-debugging-port=9222` 参数启动 Tabbit
- 等待 CDP 端口就绪
- 打开 `tabbit.cn` 聊天页面
- 启动 Python 代理

**macOS：**

```bash
chmod +x start_tabbit.sh
./start_tabbit.sh
python3 tabbit_proxy_v3.py
```

### 2. 手动启动代理

如果 Tabbit 已运行且 CDP 端口 9222 已开启，可直接启动代理：

```bash
python tabbit_proxy_v3.py
```

成功启动日志：

```
==================================================
  Tabbit Proxy v3 (Webpack + Tool Calling)
==================================================
[cdp] Connected to abc12345
[discover] Scanning webpack modules...
[discover] sendMessage: runtime(XXXXX).sendMessage (3.2s)
[discover] modes: runtime(YYYYY).modes

[proxy] http://127.0.0.1:9090
[proxy] Features: chat, tool_calling
[proxy] Models: N
```

### 3. 健康检查

```bash
curl http://127.0.0.1:9090/health
```

预期返回：

```json
{"status":"ok","modules":true,"features":["chat","tool_calling"]}
```

### 4. 查看可用模型

```bash
curl http://127.0.0.1:9090/v1/models
```

---

## 使用方法

### 非流式请求

```bash
curl http://127.0.0.1:9090/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "deepseek-v4-flash",
    "messages": [{"role": "user", "content": "Hello!"}]
  }'
```

### 流式请求

```bash
curl http://127.0.0.1:9090/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "deepseek-v4-flash",
    "stream": true,
    "messages": [{"role": "user", "content": "Hello!"}]
  }'
```

### Tool Calling（函数调用）

```bash
curl http://127.0.0.1:9090/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "deepseek-v4-flash",
    "messages": [{"role": "user", "content": "What'\''s the weather in Beijing?"}],
    "tools": [
      {
        "type": "function",
        "function": {
          "name": "get_weather",
          "description": "Get weather for a city",
          "parameters": {
            "type": "object",
            "properties": {
              "city": {"type": "string", "description": "City name"}
            },
            "required": ["city"]
          }
        }
      }
    ]
  }'
```

---

## OpenCode 配置

在 OpenCode 的 `opencode.json` 中添加以下 provider 配置：

```json
"tabbit-cn": {
  "name": "Tabbit(cn)",
  "npm": "@ai-sdk/openai-compatible",
  "options": {
    "apiKey": "sk-tabbit-local",
    "baseURL": "http://127.0.0.1:9090/v1"
  },
  "models": {
    "tabbit/priority": { "name": "Tabbit Priority" },
    "tabbit/default": { "name": "Tabbit Default" },
    "deepseek-v4-pro": { "name": "DeepSeek V4 Pro" },
    "deepseek-v4-flash": { "name": "DeepSeek V4 Flash" },
    "kimi-k2.7-code": { "name": "Kimi K2.7 Code" },
    "kimi-k2.6": { "name": "Kimi K2.6" },
    "kimi-k2.5": { "name": "Kimi K2.5" },
    "minimax-m3": { "name": "MiniMax M3" },
    "minimax-m2.7": { "name": "MiniMax M2.7" },
    "glm-5.2": { "name": "GLM 5.2" },
    "glm-5.1": { "name": "GLM 5.1" },
    "glm-5v-turbo": { "name": "GLM 5V Turbo" },
    "qwen3.5-plus": { "name": "Qwen 3.5 Plus" },
    "doubao-seed-2.1-pro": { "name": "Doubao Seed 2.1 Pro" },
    "doubao-seed-2.1-turbo": { "name": "Doubao Seed 2.1 Turbo" },
    "doubao-seed-2.0-lite": { "name": "Doubao Seed 2.0 Lite" },
    "longcat-2.0": { "name": "LongCat 2.0" },
    "longcat-flash-chat": { "name": "LongCat Flash Chat" },
    "longcat-flash-thinking": { "name": "LongCat Flash Thinking" }
  }
}
```

### 使用说明

1. **启动代理**：先运行 `start_tabbit.bat` 或手动启动 Tabbit + 代理。
2. **配置 OpenCode**：将以上配置添加到 `opencode.json`。
3. **选择模型**：在 OpenCode 中选择上述任一模型（如 `deepseek-v4-flash`）即可开始对话。

---

## 项目文件结构

```
tabbit2api-main/
├── tabbit_proxy_v3.py       # 核心代理（CDP + webpack 注入 + HTTP API）
├── start_tabbit.bat         # Windows 一键启动脚本（CMD）
├── start_tabbit.ps1         # Windows 一键启动脚本（PowerShell）
├── start_tabbit.sh          # macOS 启动脚本
├── proxy_debug.log          # 调试日志（自动生成）
└── README.md                # 本文件
```

---

## 已知限制

| 限制 | 说明 |
|---|---|
| **上下文窗口 ~20KB** | Tabbit 前端有严格的 context 大小限制，超长内容会被压缩截断 |
| **单代理实例** | 同一时间只支持一个 Tabbit 浏览器/CDP 连接 |
| **本地运行** | 代理绑定 `127.0.0.1:9090`，仅限本地访问 |
| **依赖 webpack 注入** | Tabbit 更新可能改变内部模块结构，需重新 discover |

---

## 技术栈

- **Python 标准库** — `http.server`, `json`, `threading`, `re`
- **websocket-client** — CDP WebSocket 通信
- **Chrome DevTools Protocol** — 浏览器远程控制

---

## License

MIT
