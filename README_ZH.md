[English](README.md) | [简体中文](README_ZH.md)

# antigravity-zh-title

让 Google Antigravity 在每次新建会话时，**自动把英文会话标题改成简洁的中文标题**。

## 为什么常规改法行不通（实测排查出的 4 个坑）

Google Antigravity 目前没有内置「会话标题语言」开关。直接用常规办法往往会失败，原因有四个：

1. **`GEMINI.md` 全局规则管不到标题**
   就算在 `~/.gemini/GEMINI.md` 里写死「全程用中文回复」，也只能控制对话正文；左侧边栏的 `annotations.title` 由后台服务独立生成，依然会变成英文。
2. **纯 `SessionStart` / `Stop` Hook 子进程拿不到本地接口环境变量**
   Antigravity 只会把 `ANTIGRAVITY_LS_ADDRESS` 和 `ANTIGRAVITY_CSRF_TOKEN` 注入 Agent 的 `run_command` Shell 环境；`SessionStart` 和 `Stop` Hook 子进程里**只有** `ANTIGRAVITY_CONVERSATION_ID`，因此 Hook 脚本本身无法直接调用 `ConversationService/UpdateConversation`。
3. **异步生成标题的覆盖竞态**
   Antigravity 会在首轮对话开始 2–4 秒后异步写入英文标题。如果刚开局就改名，过两秒会被系统自动覆盖回英文，必须加一层延时复核。
4. **`hooks.json` 语法陷阱**
   `PreToolUse` / `PostToolUse` 需要带 `matcher` 的嵌套对象 `{"hooks": [...]}`，而 `SessionStart` / `Stop` 必须是**扁平数组**（`[{"type": "command", "command": "..."}]`）。只要文件里有任何一个 `SessionStart` 或 `Stop` 写成了嵌套格式，Antigravity 就会拒绝加载整份 `hooks.json`（日志报错 `Failed to parse hooks file`）。

## 解决方案与工作流

本方案采用 **「`SessionStart` 静默注入 + 首轮 `run_command` 一次改名 + 5 秒后台防覆盖兜底」** 的混合架构：

```mermaid
flowchart LR
    A["新建会话发起首轮提问"] --> B["SessionStart Hook: auto_zh_title.py"]
    B -->|"已在 processed.json 中"| Z["返回 {} 直接跳过"]
    B -->|"新会话首次触发"| C["通过 injectSteps 注入一次性静默指令"]
    C --> D["Agent 首轮调用 run_command 执行 --apply-current"]
    D --> E["子代理或标题已含中文则跳过"]
    E --> F["从 transcript.jsonl 提取首条用户输入"]
    F --> G["调用轻量模型生成中文标题 (DeepSeek / OpenAI / Ollama)"]
    G --> H["调 ConversationService/UpdateConversation 改名"]
    H --> I["派生 5 秒后台守护进程 --ensure-title 防覆盖"]
```

- **后续轮次零打扰**：改名完成后会话 ID 写入 `~/.cache/antigravity-zh-title/processed.json`，后续对话 `SessionStart` 直接返回 `{}`。
- **自动跳过子代理**：检测到 `metadata.parentConversationId` 非空时自动跳过，只改主会话标题。
- **凭据隔离**：API Key 从环境变量或 `~/.gemini/config/hooks/auto_zh_title.env`（`600` 权限）读取，并通过 `curl -K -` 标准输入传请求头，不会暴露在进程命令行参数或日志里。

## 快速安装

### 方式一：一键安装脚本

```bash
git clone https://github.com/Felictycf/antigravity-zh-title.git
cd antigravity-zh-title
./install.sh
```

安装完成后，编辑 `~/.gemini/config/hooks/auto_zh_title.env`，填入你的 API Key：

```env
# DeepSeek OpenAI 兼容接口（默认）
ZH_TITLE_API_KEY=YOUR_API_KEY_HERE
ZH_TITLE_BASE_URL=https://api.deepseek.com/v1
ZH_TITLE_MODEL=deepseek-chat
ZH_TITLE_API_FORMAT=openai
```

之后在 Antigravity 里点 **New Conversation** 发第一条消息，几秒内侧边栏标题就会自动切换成中文。

### 方式二：手动配置

1. 复制脚本并赋予可执行权限：

   ```bash
   mkdir -p ~/.gemini/config/hooks
   cp hooks/auto_zh_title.py ~/.gemini/config/hooks/auto_zh_title.py
   chmod +x ~/.gemini/config/hooks/auto_zh_title.py
   ```

2. 复制 `.env.example` 为 `~/.gemini/config/hooks/auto_zh_title.env`（`chmod 600`），填入 API Key。

3. 在 `~/.gemini/config/hooks.json` 中注册 `auto-zh-title`（参考 `hooks.example.json`）：

   ```json
   {
     "auto-zh-title": {
       "SessionStart": [
         {
           "type": "command",
           "command": "python3 ~/.gemini/config/hooks/auto_zh_title.py",
           "timeout": 5
         }
       ]
     }
   }
   ```

   > **注意**：请检查 `~/.gemini/config/hooks.json` 里原有插件的所有 `SessionStart` 和 `Stop` 条目，确保它们也是扁平数组而不是 `{"hooks": [...]}`，否则整个文件都会被 Antigravity 拒载。

## 参数与模型预设

脚本优先读取进程环境变量，其次读取 `~/.gemini/config/hooks/auto_zh_title.env`（可通过 `ZH_TITLE_ENV_FILE` 自定义路径）：

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `ZH_TITLE_API_KEY` | _(必填)_ | 模型 API Key（也会回退检查 `DEEPSEEK_API_KEY`、`OPENAI_API_KEY`） |
| `ZH_TITLE_BASE_URL` | `https://api.deepseek.com/v1` | 接口地址 |
| `ZH_TITLE_MODEL` | `deepseek-chat` | 用于总结中文标题的轻量模型 ID |
| `ZH_TITLE_API_FORMAT` | `auto` | `auto` / `openai` / `anthropic`（`auto` 会在 URL 含 `anthropic` 时自动切到 Anthropic 格式） |
| `ZH_TITLE_DISABLE_THINKING` | `true` | Anthropic 格式下自动附带 `"thinking": {"type": "disabled"}`，避免推理模型把 `max_tokens` 全消耗在思考过程里 |
| `ZH_TITLE_SAFEGUARD_DELAY` | `5.0` | 防覆盖后台复核等待秒数 |
| `ZH_TITLE_ENV_FILE` | `~/.gemini/config/hooks/auto_zh_title.env` | 自定义配置文件路径 |

### 常用模型预设

- **DeepSeek V4 Flash（Anthropic 兼容端点，实测约 0.6 秒）**：
  ```env
  ZH_TITLE_API_KEY=YOUR_API_KEY_HERE
  ZH_TITLE_BASE_URL=https://api.deepseek.com/anthropic
  ZH_TITLE_MODEL=deepseek-v4-flash
  ZH_TITLE_API_FORMAT=anthropic
  ZH_TITLE_DISABLE_THINKING=true
  ```
- **本地 Ollama**：
  ```env
  ZH_TITLE_API_KEY=ollama
  ZH_TITLE_BASE_URL=http://127.0.0.1:11434/v1
  ZH_TITLE_MODEL=qwen2.5:7b
  ZH_TITLE_API_FORMAT=openai
  ```

## 测试与排错

- **测试 `SessionStart` 注入输出**：
  ```bash
  echo '{"conversationId":"test-conv"}' | python3 ~/.gemini/config/hooks/auto_zh_title.py
  ```
- **在 Antigravity 会话内测试完整改名流程（`--inline`）**：
  ```bash
  python3 -c 'import json, os; cid=os.environ["ANTIGRAVITY_CONVERSATION_ID"]; print(json.dumps({"conversationId": cid, "lastUserInput": "测试中文会话标题"}))' \
    | python3 ~/.gemini/config/hooks/auto_zh_title.py --inline
  ```
- **查看执行日志**：
  `~/.cache/antigravity-zh-title/hook.log`
- **排查 `hooks.json` 解析失败（macOS）**：
  查看 `~/Library/Logs/Antigravity/language_server.log` 中的 `hooks.go` / `Failed to parse hooks file` 报错。

## 已知限制

- 需要首轮对话具备 `run_command` 工具权限（常规 Agent 模式均支持；无终端工具的纯只读模式会自动跳过）。
- 依赖 Antigravity 的 `SessionStart` Hook（`injectSteps`）与本地 `ConversationService` 接口。

## 卸载

1. 从 `~/.gemini/config/hooks.json` 中删除 `"auto-zh-title"` 字段。
2. 删除 `~/.gemini/config/hooks/auto_zh_title.py`、`~/.gemini/config/hooks/auto_zh_title.env` 以及 `~/.cache/antigravity-zh-title/`。

## 协议

MIT
