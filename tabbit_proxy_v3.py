#!/usr/bin/env python3
"""
Tabbit Chat Proxy v3 — Webpack Module Injection + Tool Calling
================================================================
通过 CDP 调用 Tabbit 内部 webpack 模块，支持 agent tool calling。

启动:  python3 tabbit_proxy_v3.py
"""

import json, os, sys, time, uuid, threading, re
from http.server import HTTPServer, BaseHTTPRequestHandler
from socketserver import ThreadingMixIn
import websocket

CDP_URL = "http://127.0.0.1:9222"
HOST = "127.0.0.1"
PORT = 9090
TIMEOUT_S = 180
CHAT_URL = "https://web.tabbit.com/chat/new"

# Windows 默认 Tabbit 安装路径检测
DEFAULT_TABBIT_PATHS_WIN = [
    os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "tabbit", "Tabbit.exe"),
    os.path.join(os.environ.get("LOCALAPPDATA", ""), "Tabbit", "Tabbit.exe"),
    os.path.join(os.environ.get("ProgramFiles", ""), "Tabbit", "Tabbit.exe"),
    os.path.join(os.environ.get("ProgramFiles(x86)", ""), "Tabbit", "Tabbit.exe"),
    # "Tabbit Browser" 安装路径（新版本命名）
    os.path.join(os.environ.get("LOCALAPPDATA", ""), "Tabbit Browser", "Application", "Tabbit Browser.exe"),
]

MODELS = {
    "tabbit/priority": "priority",
    "tabbit/default": "Default",
    "deepseek-v4-pro": "DeepSeek-V4-Pro", "deepseek-v4-flash": "DeepSeek-V4-Flash",
    "kimi-k2.7-code": "Kimi-K2.7-Code", "kimi-k2.6": "Kimi-K2.6", "kimi-k2.5": "Kimi-K2.5",
    "minimax-m3": "MiniMax-M3", "minimax-m2.7": "MiniMax-M2.7",
    "glm-5.2": "GLM-5.2", "glm-5.1": "GLM-5.1", "glm-5v-turbo": "GLM-5V-Turbo",
    "qwen3.5-plus": "Qwen3.5-Plus",
    "doubao-seed-2.1-pro": "Doubao-Seed-2.1-Pro", "doubao-seed-2.1-turbo": "Doubao-Seed-2.1-Turbo",
    "doubao-seed-2.0-lite": "Doubao-Seed-2.0-lite",
    "longcat-2.0": "LongCat-2.0", "longcat-flash-chat": "LongCat-Flash-Chat",
    "longcat-flash-thinking": "LongCat-Flash-Thinking",
    "gpt-5.5": "GPT-5.5", "gpt-5.4": "GPT-5.4", "gpt-5.2-chat": "GPT-5.2-Chat",
    #"claude-opus-4.8": "Claude-Opus-4.8", "claude-opus-4.7": "Claude-Opus-4.7",
    #"claude-sonnet-4.6": "Claude-Sonnet-4.6", "claude-haiku-4.5": "Claude-Haiku-4.5",
    #"gemini-3.5-flash": "Gemini-3.5-Flash", "gemini-3.1-pro": "Gemini-3.1-Pro",
}

PRIORITY_CHAIN = ["LongCat-2.0"]

# ─── Tool Calling Support ────────────────────────────────────────────────────

TOOL_CALL_INSTRUCTION = """## Available Tools

You have access to the following tools. To use a tool, output EXACTLY this format in your response:

<tool_call>
{"name": "tool_name", "arguments": {"arg1": "value1", "arg2": "value2"}}
</tool_call>

Rules:
- You may include multiple <tool_call> blocks if needed
- Tool calls must be valid JSON
- If you don't need any tools, respond normally without tool call blocks
- After a tool call, do NOT add any other text

{tools_text}"""

def format_tools_for_prompt(tools):
    """Convert OpenAI tools format to text for system prompt."""
    if not tools:
        return ""
    parts = []
    for tool in tools:
        func = tool.get("function", {})
        name = func.get("name", "unknown")
        desc = func.get("description", "")
        params = func.get("parameters", {})
        parts.append(f"### {name}\nDescription: {desc}")
        if params:
            parts.append(f"Parameters: {json.dumps(params, ensure_ascii=False)}")
    return "\n\n".join(parts)


def inject_tools_into_messages(messages, tools):
    """Inject tool definitions into system message."""
    if not tools:
        return messages

    tools_text = format_tools_for_prompt(tools)
    instruction = TOOL_CALL_INSTRUCTION.replace("{tools_text}", tools_text)

    # Find system message or create one
    result = []
    has_system = False
    for msg in messages:
        if msg.get("role") == "system":
            has_system = True
            content = msg.get("content", "")
            if isinstance(content, list):
                content = " ".join(
                    p.get("text", "") if isinstance(p, dict) else str(p)
                    for p in content
                )
            result.append({
                "role": "system",
                "content": content + "\n\n" + instruction
            })
        else:
            result.append(msg)

    if not has_system:
        result.insert(0, {"role": "system", "content": instruction})

    return result


def parse_tool_calls(text):
    """Parse tool call blocks from model response."""
    if not text:
        return None, text

    pattern = r'<tool_call>\s*(\{.*?\})\s*</tool_call>'
    matches = re.findall(pattern, text, re.DOTALL)

    if not matches:
        return None, text

    tool_calls = []
    for i, match in enumerate(matches):
        try:
            call = json.loads(match)
            name = call.get("name", "")
            arguments = call.get("arguments", {})
            tool_calls.append({
                "id": f"call_{uuid.uuid4().hex[:24]}",
                "type": "function",
                "function": {
                    "name": name,
                    "arguments": json.dumps(arguments, ensure_ascii=False)
                }
            })
        except json.JSONDecodeError:
            continue

    if not tool_calls:
        return None, text

    # Remove tool call blocks from text to get clean content
    clean_text = re.sub(pattern, '', text, flags=re.DOTALL).strip()
    return tool_calls, clean_text


# ─── CDP Connection ──────────────────────────────────────────────────────────

_ws = None
_ws_closed = False
_msg_id = 0
_msg_lock = threading.Lock()
_response_map = {}
_response_map_lock = threading.Lock()


def cdp_send(method, params=None, timeout=30):
    global _msg_id, _ws, _ws_closed
    # Auto-reconnect if connection was lost
    if _ws_closed:
        print("[cdp] Socket closed, reconnecting...", flush=True)
        _reconnect()
    with _msg_lock:
        _msg_id += 1
        mid = _msg_id
    msg = {"id": mid, "method": method}
    if params:
        msg["params"] = params
    try:
        _ws.send(json.dumps(msg))
    except (websocket.WebSocketConnectionClosedException, OSError) as e:
        print(f"[cdp] Send failed ({e}), reconnecting and retrying...", flush=True)
        _reconnect()
        _ws.send(json.dumps(msg))
    deadline = time.time() + timeout
    while time.time() < deadline:
        with _response_map_lock:
            if mid in _response_map:
                resp = _response_map.pop(mid)
                if "error" in resp:
                    raise RuntimeError(f"CDP error: {resp['error']}")
                return resp.get("result", {})
        time.sleep(0.05)
    raise TimeoutError(f"CDP timeout for {method}")


def _ws_reader():
    global _ws, _ws_closed
    while True:
        try:
            raw = _ws.recv()
            if not raw:
                print("[cdp] reader: empty recv, continuing", flush=True)
                continue
            msg = json.loads(raw)
            mid = msg.get("id")
            if mid is not None:
                with _response_map_lock:
                    _response_map[mid] = msg
        except websocket.WebSocketTimeoutException:
            continue
        except websocket.WebSocketConnectionClosedException:
            print("[cdp] reader: connection closed", flush=True)
            _ws_closed = True
            break
        except Exception as e:
            print(f"[cdp] reader error: {e} (continuing)", flush=True)


def get_tabbit_page():
    import urllib.request
    try:
        resp = urllib.request.urlopen(f"{CDP_URL}/json", timeout=5)
        targets = json.loads(resp.read())
    except Exception:
        return None
    tabbit = [t for t in targets if "tabbit" in t.get("url", "").lower()
              and t.get("type") in ("page", "webview")]
    if not tabbit:
        return None
    chat_pages = [t for t in tabbit if "/chat/" in t.get("url", "")]
    session_pages = [t for t in tabbit if "/session/" in t.get("url", "")]
    candidates = chat_pages or session_pages or tabbit
    return candidates[0]["id"]


def find_tabbit_windows():
    """Auto-detect Tabbit executable path on Windows."""
    if sys.platform != "win32":
        return None
    for p in DEFAULT_TABBIT_PATHS_WIN:
        if os.path.isfile(p):
            return p
    return None


def launch_tabbit_windows():
    """Launch Tabbit with CDP on Windows if not already running."""
    if sys.platform != "win32":
        return False
    import subprocess
    tabbit_exe = find_tabbit_windows()
    if not tabbit_exe:
        print("[launch] Tabbit not found on Windows", flush=True)
        return False
    # Kill existing Tabbit
    subprocess.run(["taskkill", "/f", "/im", "Tabbit.exe"],
                   capture_output=True, timeout=5)
    time.sleep(2)
    # Launch with CDP
    print(f"[launch] Starting Tabbit from: {tabbit_exe}", flush=True)
    subprocess.Popen(
        [tabbit_exe,
         "--remote-debugging-port=9222",
         "--remote-allow-origins=*",
         "--no-first-run",
         "--disable-gpu",
         "--disable-extensions"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    # Wait for CDP
    import urllib.request
    for i in range(30):
        time.sleep(1)
        try:
            urllib.request.urlopen(f"{CDP_URL}/json/version", timeout=2)
            print(f"[launch] CDP ready after {i+1}s", flush=True)
            return True
        except Exception:
            pass
    print("[launch] CDP not ready after 30s", flush=True)
    return False


def cdp_connect():
    global _ws
    page_id = get_tabbit_page()
    if not page_id:
        # Auto-launch Tabbit on Windows if CDP fails
        if sys.platform == "win32":
            print("[cdp] Tabbit not found, attempting auto-launch...", flush=True)
            if launch_tabbit_windows():
                page_id = get_tabbit_page()
        if not page_id:
            raise RuntimeError("No Tabbit page found. "
                               "Make sure Tabbit is running with --remote-debugging-port=9222")
    _ws = websocket.create_connection(
        f"ws://127.0.0.1:9222/devtools/page/{page_id}", timeout=300)
    t = threading.Thread(target=_ws_reader, daemon=True)
    t.start()
    cdp_send("Runtime.enable")
    cdp_send("Page.enable")
    print(f"[cdp] Connected to {page_id[:8]}", flush=True)
    return page_id


def _reconnect():
    """Reconnect CDP websocket after connection loss."""
    global _ws, _ws_closed, _response_map
    try:
        _ws.close()
    except:
        pass
    _response_map.clear()
    time.sleep(1)
    page_id = get_tabbit_page()
    if not page_id:
        raise RuntimeError("Cannot reconnect: no Tabbit page found")
    _ws = websocket.create_connection(
        f"ws://127.0.0.1:9222/devtools/page/{page_id}", timeout=300)
    _ws_closed = False
    t = threading.Thread(target=_ws_reader, daemon=True)
    t.start()
    cdp_send("Runtime.enable")
    cdp_send("Page.enable")
    print(f"[cdp] Reconnected to {page_id[:8]}", flush=True)


def ensure_chat_page():
    """Always navigate to /chat/new for a fresh page."""
    print(f"[cdp] Navigating to /chat/new ...", flush=True)
    cdp_send("Page.navigate", {"url": CHAT_URL})
    time.sleep(5)
    for _ in range(10):
        try:
            r = cdp_send("Runtime.evaluate", {
                "expression": "!!window.webpackChunk_N_E",
                "returnByValue": True,
            }, timeout=5)
            if r.get("result", {}).get("value"):
                print("[cdp] Webpack ready", flush=True)
                return
        except:
            pass
        time.sleep(1)
    print("[cdp] Warning: webpack may not be ready", flush=True)


# ─── Dynamic Webpack Module Discovery ────────────────────────────────────────

DISCOVER_JS = r"""
(() => {
    let r = null;
    self.webpackChunk_N_E.push([[Symbol("discover")], {}, (req) => { r = req; }]);
    if (!r) return JSON.stringify({error: "no_runtime"});

    const result = {};
    for (let id = 0; id < 100000; id++) {
        if (result.sendMessage) break;
        try {
            const mod = r(id);
            if (!mod) continue;
            for (const k of Object.keys(mod)) {
                if (typeof mod[k] !== 'function') continue;
                const src = mod[k].toString().slice(0, 1500);
                if (src.includes('messageId:') && src.includes('selectedModels:') && src.includes('mod:')) {
                    result.sendMessage = {id, key: k};
                    break;
                }
            }
        } catch {}
    }

    for (let id = 0; id < 200000; id++) {
        if (result.modes) break;
        try {
            const mod = r(id);
            if (!mod) continue;
            for (const k of Object.keys(mod)) {
                const v = mod[k];
                if (v && typeof v === 'object' && !Array.isArray(v) && v.ASK && v.AGENT && v.POWER_AGENT) {
                    result.modes = {id, key: k, values: [v.ASK, v.AGENT]};
                    break;
                }
            }
        } catch {}
    }

    return JSON.stringify(result);
})()
"""


def discover_modules():
    print("[discover] Scanning webpack modules...", flush=True)
    t0 = time.time()
    try:
        result = cdp_send("Runtime.evaluate", {
            "expression": DISCOVER_JS,
            "returnByValue": True,
            "timeout": 30000,
        }, timeout=35)
    except Exception as e:
        print(f"[discover] Error: {e}", flush=True)
        return None

    val = result.get("result", {}).get("value")
    if not val:
        return None

    modules = json.loads(val)
    elapsed = time.time() - t0

    sm = modules.get("sendMessage")
    md = modules.get("modes")
    if sm:
        print(f"[discover] sendMessage: runtime({sm['id']}).{sm['key']} ({elapsed:.1f}s)", flush=True)
    else:
        print(f"[discover] sendMessage NOT FOUND ({elapsed:.1f}s)", flush=True)
    if md:
        print(f"[discover] modes: runtime({md['id']}).{md['key']}", flush=True)
    else:
        print(f"[discover] modes NOT FOUND", flush=True)

    return modules if sm and md else None


# ─── Chat via Webpack ───────────────────────────────────────────────────────

def make_chat_js(sm_id, sm_key, md_id, md_key):
    return rf"""
(async () => {{
    let __r = null;
    self.webpackChunk_N_E.push([[Symbol("chat")], {{}}, (req) => {{ __r = req; }}]);
    if (!__r) return JSON.stringify({{ok:false, error:"no_runtime"}});

    const sendMessage = __r({sm_id}).{sm_key};
    const modes = __r({md_id}).{md_key};
    if (typeof sendMessage !== 'function') return JSON.stringify({{ok:false, error:"no_sendMessage"}});
    if (!modes?.ASK) return JSON.stringify({{ok:false, error:"no_modes_ASK"}});

    const prompt = $PROMPT;
    const selectedModel = $MODEL;
    const timeoutMs = $TIMEOUT;

    let settled = false, resultPayload = null;

    function findAssistant(msgs) {{
        for (let i = msgs.length - 1; i >= 0; i--)
            if (msgs[i]?.type === "assistant") return msgs[i];
        return null;
    }}

    function collectText(node) {{
        if (!node) return "";
        const parts = [];
        function visit(n) {{
            if (!n) return;
            if (Array.isArray(n)) {{ n.forEach(visit); return; }}
            if (typeof n === "string") {{ parts.push(n); return; }}
            if (typeof n !== "object") return;
            if (n.type === "assistant" && typeof n.content === "string") parts.push(n.content);
            if (Array.isArray(n.messages)) visit(n.messages);
            if (Array.isArray(n.content)) visit(n.content);
        }}
        visit(node.messages || []);
        return parts.join("").trim();
    }}

        var _settleSource = null;
        function settle(p, src) {{ if (!settled) {{ settled = true; resultPayload = p; _settleSource = src || '?'; }} }}

    function check() {{
        const a = findAssistant(state.messages);
        if (!a || a.generating) {{ if(!a) console.log('CHECK: no assistant'); else console.log('CHECK: still generating'); return false; }}
        if (a.messages?.some(e => e?.type === "login")) {{ console.log('CHECK: login_required'); settle({{ok:false, error:"login_required"}}); return true; }}
        const errs = (a.messages||[]).filter(e=>e?.type==="error").map(e=>(e.code?"["+e.code+"] ":"")+(e.content||e.message||""));
        const realErrors = errs.filter(e => !e.includes('欢迎使用'));
        if (realErrors.length) {{ console.log('CHECK: real errors', realErrors); settle({{ok:false, error:"tabbit_error", detail:realErrors.join("\\n")}}); return true; }}
        if (errs.length) {{ console.log('CHECK: only welcome, skip'); return false; }}
        const t = collectText(a);
        if (t) {{ console.log('CHECK: text found'); settle({{ok:true, text:t}}); return true; }}
        console.log('CHECK: nothing found');
        return false;
    }}

    const state = {{messages:[]}};
    const setMessages = (_s, u) => {{ state.messages = typeof u==="function"?u(state.messages):u; check(); }};
    setTimeout(() => settle({{ok:false, error:"timeout"}}), timeoutMs);

    try {{
        await sendMessage({{
            messageId: null, message: prompt, originHTML: "", references: [],
            sessionId: "", model: selectedModel, selectedModels: [selectedModel],
            mod: modes.ASK, url: "", source: "singleSession", useDirectApi: false,
            models: [], updateSessionId:()=>{{}}, setMessages,
            setSessionTitle:()=>{{}}, shouldApplyAutoSessionTitle:()=>true,
            onBeforeSend:()=>{{}}, startGenerating:()=>{{}},
            stopGenerating:()=>{{ /* Tabbit calls this during normal flow - do NOT settle */ }},
            associateTabWithSession:()=>{{}}, updateBrowserUseStatus:()=>{{}},
            errorMessages:{{}}, onModelChange:()=>{{}}, refreshModels:()=>{{}},
            onChatFinish:()=>{{ if (!resultPayload) setTimeout(()=>settle({{ok:false, error:"chatFinished"}}), 100); }},
            onFailed:(...a)=>{{ console.warn("sendMessage onFailed", a); if (!resultPayload) setTimeout(()=>settle({{ok:false, error:"send_failed", detail:a.map(String).join(" | ")}}), 100); }},
        }});
    }} catch(e) {{ settle({{ok:false, error:"send_threw", detail:String(e)}}); }}

    while (!resultPayload) await new Promise(r=>setTimeout(r,200));

    if (resultPayload.ok) {{
        const a = findAssistant(state.messages);
        const t = collectText(a);
        if (t) resultPayload.text = t;
    }}
    return JSON.stringify(resultPayload);
}})()
"""


_module_info = None


def squeeze_prompt(text, max_chars=15000):
    """Ultra-aggressive prompt compression down to ~max_chars.

    Strategies applied in order:
    1. Remove all XML/HTML tags
    2. Remove markdown formatting (headings, bold, code, lists)
    3. Shorten verbose prefixes (Description: → D:)
    4. Collapse whitespace aggressively
    5. Remove decorative separators
    6. Strip empty/whitespace-only lines
    7. If still too large, truncate middle sections heuristically
    """
    original_len = len(text)
    if original_len <= max_chars:
        return text

    # Phase 1: Strip all XML/HTML tags
    text = re.sub(r'<[^>]+>', '', text)

    # Phase 2: Remove markdown formatting markers
    text = re.sub(r'^#{1,6}\s+', '', text, flags=re.MULTILINE)  # Heading markers
    text = re.sub(r'\*\*([^*]+)\*\*', r'\1', text)  # Bold
    text = re.sub(r'__([^_]+)__', r'\1', text)
    text = re.sub(r'`([^`]+)`', r'\1', text)  # Inline code
    text = re.sub(r'^\s*[\-\*]\s+', '', text, flags=re.MULTILINE)  # List markers
    text = re.sub(r'^\s*\d+\.\s+', '', text, flags=re.MULTILINE)  # Numbered lists
    text = re.sub(r'^>\s+', '', text, flags=re.MULTILINE)  # Blockquotes

    # Phase 3: Shorten verbose prefixes
    replacements = [
        (r'Description:\s*', 'D: '),
        (r'Parameters:\s*', 'P: '),
        (r'Returns:\s*', 'R: '),
        (r'Arguments:\s*', 'Args: '),
        (r'Required\.\s*', ''), (r'Required\s*', ''),
        (r'Optional\.\s*', ''),
        (r'Example:\s*', 'e.g. '),
        (r'Rules:\s*', ''),
        (r'Summary:\s*', ''),
        (r'Context:\s*', ''),
        (r'Available Tools:\s*', 'Tools:\n'),
        (r'Tool Calls:\s*', 'Calls:\n'),
        (r'\\\\n\\s*', '\n'),
        (r'```\w*', ''),  # Code fences
        (r'```', ''),
        # Shorten long common patterns in skill descriptions
        (r'Use this (when|for|to) .{10,200}?\.', ''),
        (r'Use when .{10,150}?\.', ''),
        (r'This skill .{10,150}?\.', ''),
        (r'Triggers: .*?(?:\n|$)', ''),
    ]
    for pattern, replacement in replacements:
        text = re.sub(pattern, replacement, text, flags=re.IGNORECASE | re.DOTALL)

    # Phase 4: Compact JSON-like structures inline
    text = re.sub(r'\{([^}]{3,200}?)\}', lambda m: '{' + re.sub(r'\s+', '', m.group(1)) + '}', text)

    # Phase 5: Collapse whitespace
    text = re.sub(r'[ \t]+', ' ', text)
    text = re.sub(r'\n{3,}', '\n\n', text)
    text = re.sub(r'[ \t]+\n', '\n', text)
    text = text.strip()

    # Phase 6: Remove decorative separators and empty lines
    lines = [l.rstrip() for l in text.split('\n')]
    lines = [l for l in lines if l.strip() and not re.match(r'^[=\-_\*]{3,}$', l.strip())]
    text = '\n'.join(lines)

    # Phase 7: If still too large, aggressive truncation keeping only essentials
    if len(text) > max_chars:
        # After removing formatting, most important content is at start (instructions) and end (user query).
        # dynamically calculate split to hit max_chars target
        overhead = 50  # for "... [truncated ...] ..." markers
        available = max_chars - overhead
        # Keep 80% from start (core instructions), 20% from end (user query)
        first_keep = int(available * 0.80)
        last_keep = available - first_keep
        text = text[:first_keep] + "\n... [sys prompt truncated, see below] ...\n" + text[-last_keep:]

    compressed_len = len(text)
    ratio = compressed_len / original_len * 100 if original_len > 0 else 100
    print(f"[squeeze] {original_len}c -> {compressed_len}c ({ratio:.0f}%)", flush=True)
    return text


def send_chat(prompt, model, timeout_s=TIMEOUT_S):
    global _module_info
    if not _module_info:
        return {"ok": False, "error": "modules_not_discovered"}

    # Ultra-aggressive compression
    prompt = squeeze_prompt(prompt, max_chars=18000)

    sm = _module_info["sendMessage"]
    md = _module_info["modes"]

    # For large prompts, store in window via separate CDP call first.
    # This avoids any CDP expression size limit on the main Runtime.evaluate call.
    use_prompt_var = len(prompt) > 20000
    if use_prompt_var:
        try:
            cdp_send("Runtime.evaluate", {
                "expression": f"window.__tbp = {json.dumps(prompt)};",
                "returnByValue": False,
            })
            print(f"[chat] Stored prompt in window.__tbp ({len(prompt)}c)", flush=True)
        except Exception as e:
            print(f"[chat] Prompt pre-store failed: {e}, falling back", flush=True)
            use_prompt_var = False

    js = make_chat_js(sm["id"], sm["key"], md["id"], md["key"])
    if use_prompt_var:
        js = js.replace("$PROMPT", "window.__tbp")
    else:
        js = js.replace("$PROMPT", json.dumps(prompt))
    js = js.replace("$MODEL", json.dumps(model)) \
           .replace("$TIMEOUT", str(int(timeout_s * 1000)))

    try:
        result = cdp_send("Runtime.evaluate", {
            "expression": js, "awaitPromise": True,
            "returnByValue": True, "timeout": (timeout_s + 10) * 1000,
        }, timeout=timeout_s + 15)
    except Exception as e:
        return {"ok": False, "error": "cdp_error", "detail": str(e)}

    val = result.get("result", {}).get("value")
    if not val:
        return {"ok": False, "error": "empty_result"}
    try:
        return json.loads(val)
    except:
        return {"ok": False, "error": "parse_error", "detail": str(val)[:500]}


# ─── HTTP Server ─────────────────────────────────────────────────────────────

def sse_chunk(data, model="tabbit", stop=False):
    return f"data: {json.dumps(data)}\n\n"


def build_content(messages):
    parts = []
    for m in messages:
        role, content = m.get("role", ""), m.get("content", "")
        if isinstance(content, list):
            content = " ".join(
                p.get("text", "") if isinstance(p, dict) else str(p)
                for p in content
            )
        if role == "system": parts.append(f"[System]\n{content}")
        elif role == "user": parts.append(content)
        elif role == "assistant": parts.append(f"[Assistant]\n{content}")
    return "\n\n".join(parts)


def resolve_model(requested):
    key = requested.lower().strip()
    if key in ("default", "tabbit/priority", ""): return PRIORITY_CHAIN[0]
    if key in MODELS: return MODELS[key]
    for k, v in MODELS.items():
        if v.lower() == key: return v
    return requested


class Handler(BaseHTTPRequestHandler):
    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")

    def _json(self, data, code=200):
        body = json.dumps(data).encode()
        self.send_response(code); self._cors()
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers(); self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204); self._cors(); self.end_headers()

    def do_GET(self):
        if self.path == "/health":
            self._json({"status": "ok", "modules": bool(_module_info), "features": ["chat", "tool_calling"]})
        elif self.path == "/v1/models":
            self._json({"object": "list", "data": [
                {"id": k, "object": "model", "owned_by": "tabbit"} for k in MODELS
            ]})
        else:
            self.send_response(404); self.end_headers()

    def do_POST(self):
        if self.path != "/v1/chat/completions":
            self.send_response(404); self.end_headers(); return

        cl = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(cl)
        with open("proxy_debug.log", "a", encoding="utf-8") as f:
            f.write("=" * 60 + "\n")
            f.write(f"[debug] POST {self.path}\n")
            for h, v in self.headers.items():
                f.write(f"[debug]   {h}: {v}\n")
            f.write(f"[debug] body ({cl}B): {body.decode('utf-8', errors='replace')[:2000]}\n")
            f.write("=" * 60 + "\n")

        try:
            req = json.loads(body)
        except:
            self._json({"error": "bad request"}, 400); return

        messages = req.get("messages", [])
        tools = req.get("tools", [])
        tool_choice = req.get("tool_choice", "auto")

        if not messages:
            self._json({"error": "no messages"}, 400); return

        # Inject tools into system prompt if present
        if tools and tool_choice != "none":
            messages = inject_tools_into_messages(messages, tools)

        content = build_content(messages)
        model = resolve_model(req.get("model", "default"))
        stream = req.get("stream", False)
        has_tools = bool(tools)
        print(f"[chat] model={model} stream={stream} tools={has_tools} msg={content[:80]}...", flush=True)

        models_to_try = [model]
        if model in PRIORITY_CHAIN:
            models_to_try = PRIORITY_CHAIN[PRIORITY_CHAIN.index(model):]

        last_error = None
        for try_model in models_to_try:
            t0 = time.time()
            result = send_chat(content, try_model)
            elapsed = time.time() - t0

            if result.get("ok") and result.get("text"):
                text = result["text"]
                print(f"[chat] OK ({try_model}, {elapsed:.1f}s, {len(text)}c)", flush=True)

                # Parse tool calls if tools were provided
                tool_calls, clean_text = (None, text)
                if tools and tool_choice != "none":
                    tool_calls, clean_text = parse_tool_calls(text)
                    if tool_calls:
                        print(f"[chat] Parsed {len(tool_calls)} tool call(s)", flush=True)

                if stream:
                    self._stream(text, try_model, tool_calls, clean_text)
                else:
                    self._full(text, try_model, tool_calls, clean_text)
                return
            last_error = result.get("detail", result.get("error", "unknown"))
            print(f"[chat] {try_model} failed: {str(last_error)[:80]}", flush=True)
            if result.get("error") == "login_required": break

        self._json({"error": f"All failed: {last_error}"}, 500)

    def _full(self, text, model, tool_calls=None, clean_text=None):
        choice = {
            "index": 0,
            "message": {
                "role": "assistant",
                "content": clean_text if tool_calls else text,
            },
            "finish_reason": "tool_calls" if tool_calls else "stop",
        }
        if tool_calls:
            choice["message"]["tool_calls"] = tool_calls
            # Ensure content is null when tool_calls present (OpenAI convention)
            if not clean_text:
                choice["message"]["content"] = None

        self._json({
            "id": f"chatcmpl-{uuid.uuid4().hex[:8]}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": model,
            "choices": [choice],
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        })

    def _stream(self, text, model, tool_calls=None, clean_text=None):
        self.send_response(200); self._cors()
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache"); self.end_headers()

        if tool_calls:
            # Stream tool calls
            chunk = {
                "id": f"chatcmpl-{uuid.uuid4().hex[:8]}", "object": "chat.completion.chunk",
                "created": int(time.time()), "model": model,
                "choices": [{"index": 0, "delta": {"role": "assistant", "content": None, "tool_calls": tool_calls}, "finish_reason": "tool_calls"}]
            }
            self.wfile.write(sse_chunk(chunk, model=model).encode())
            self.wfile.flush()
        else:
            # Stream text in chunks (first chunk must include role:assistant per OpenAI spec)
            first = True
            for i in range(0, len(text), 20):
                delta = {"content": text[i:i+20]}
                if first:
                    delta["role"] = "assistant"
                    first = False
                chunk = {
                    "id": f"chatcmpl-{uuid.uuid4().hex[:8]}", "object": "chat.completion.chunk",
                    "created": int(time.time()), "model": model,
                    "choices": [{"index": 0, "delta": delta, "finish_reason": None}]
                }
                self.wfile.write(sse_chunk(chunk, model=model).encode())
                self.wfile.flush()

        # Final chunk with stop
        final = {
            "id": f"chatcmpl-{uuid.uuid4().hex[:8]}", "object": "chat.completion.chunk",
            "created": int(time.time()), "model": model,
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]
        }
        self.wfile.write(sse_chunk(final, model=model).encode())
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

    def log_message(self, format, *args): pass


class ThreadedHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True


def main():
    global _module_info
    print("=" * 50, flush=True)
    print("  Tabbit Proxy v3 (Webpack + Tool Calling)", flush=True)
    print("=" * 50, flush=True)

    try:
        cdp_connect()
    except Exception as e:
        print(f"[error] CDP: {e}", flush=True); sys.exit(1)

    ensure_chat_page()
    _module_info = discover_modules()
    if not _module_info:
        print("[error] Module discovery failed", flush=True); sys.exit(1)

    server = ThreadedHTTPServer((HOST, PORT), Handler)
    print(f"\n[proxy] http://{HOST}:{PORT}", flush=True)
    print(f"[proxy] Features: chat, tool_calling", flush=True)
    print(f"[proxy] Models: {len(MODELS)}\n", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down...", flush=True); server.shutdown()


if __name__ == "__main__":
    main()
