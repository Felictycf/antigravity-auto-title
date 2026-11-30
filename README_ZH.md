[English](README.md) | [简体中文](README_ZH.md)

# antigravity-auto-title

让 Google Antigravity 在每次新建会话时，**自动生成中文或任意目标语言的会话标题**，替代默认的纯英文标题。

默认配置（`AUTO_TITLE_LANG=auto`）会**自动跟随你第一条消息的语言**，也可以固定指定任意语言：**简体/繁体中文（`zh`、`zh-TW`）、日语（`ja`）、韩语（`ko`）、西/法/德/俄/阿拉伯语等，或任何自定义语言**。

## 为什么常规改法行不通（实测排查出的 4 个坑）

Google Antigravity 目前没有内置「会话标题语言」开关。直接用常规办法往往会失败，原因有四个：

1. **`GEMINI.md` 全局规则管不到标题**
   就算在 `~/.gemini/GEMINI.md` 里写死「全程用中文（或其他语言）回复」，也只能控制对话正文；左侧边栏的 `annotations.title` 由后台服务独立生成，依然会变成英文。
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
    A["新建会话发起首轮提问"] --> B["SessionStart Hook: auto_title.py"]
    B -->|"已在 processed.json 中"| Z["返回 {} 直接跳过"]
    B -->|"新会话首次触发"| C["通过 injectSteps 注入一次性静默指令"]
    C --> D["Agent 首轮调用 run_command 执行 --apply-current"]
    D --> E["子代理或标题已匹配目标文字则跳过"]
    E --> F["从 transcript.jsonl 提取首条用户输入"]
    F --> G["按 AUTO_TITLE_LANG (auto 或指定语言) 生成标题"]
    G --> H["调 ConversationService/UpdateConversation 改名"]
    H --> I["派生 5 秒后台守护进程 --ensure-title 精确比对防覆盖"]
```

- **后续轮次零打扰**：改名完成后会话 ID 写入 `~/.cache/antigravity-auto-title/processed.json`，后续对话 `SessionStart` 直接返回 `{}`。
- **自动跳过子代理**：检测到 `metadata.parentConversationId` 非空时自动跳过，只改主会话标题。
- **全语种防覆盖兜底**：改名后 `--ensure-title` 等待 5 秒复核当前标题是否等于目标标题，即使使用法语、西语、德语等拉丁字母语言也能准确识别并防止被系统异步英文标题覆盖。
- **凭据隔离**：API Key 从环境变量或 `~/.gemini/config/hooks/auto_title.env`（`600` 权限）读取，并通过 `curl -K -` 标准输入传请求头，不会暴露在进程命令行参数或日志里。

## 快速安装

### 方式一：一键安装脚本

```bash
git clone https://github.com/Felictycf/antigravity-auto-title.git
cd antigravity-auto-title
./install.sh
```

安装完成后，编辑 `~/.gemini/config/hooks/auto_title.env`，填入你的 API Key（如需固定语言可修改 `AUTO_TITLE_LANG`）：

```env
# 目标语言：auto（默认，自动跟随提问语言）、zh、zh-TW、ja、ko、es、fr、de、ru、ar 等
AUTO_TITLE_LANG=auto

# DeepSeek OpenAI 兼容接口（默认）
AUTO_TITLE_API_KEY=YOUR_API_KEY_HERE
AUTO_TITLE_BASE_URL=https://api.deepseek.com/v1
AUTO_TITLE_MODEL=deepseek-chat
AUTO_TITLE_API_FORMAT=openai
```

之后在 Antigravity 里点 **New Conversation** 发第一条消息，几秒内侧边栏标题就会自动切换成匹配你提问或指定语言的标题。

### 方式二：手动配置

1. 复制脚本并赋予可执行权限：

   ```bash
   mkdir -p ~/.gemini/config/hooks
   cp hooks/auto_title.py ~/.gemini/config/hooks/auto_title.py
   chmod +x ~/.gemini/config/hooks/auto_title.py
   ```

2. 复制 `.env.example` 为 `~/.gemini/config/hooks/auto_title.env`（`chmod 600`），填入 API Key 与 `AUTO_TITLE_LANG`。

3. 在 `~/.gemini/config/hooks.json` 中注册 `auto-title`（参考 `hooks.example.json`）：

   ```json
   {
     "auto-title": {
       "SessionStart": [
         {
           "type": "command",
           "command": "python3 ~/.gemini/config/hooks/auto_title.py",
           "timeout": 5
         }
       ]
     }
   }
   ```

   > **注意**：请检查 `~/.gemini/config/hooks.json` 里原有插件的所有 `SessionStart` 和 `Stop` 条目，确保它们也是扁平数组而不是 `{"hooks": [...]}`，否则整个文件都会被 Antigravity 拒载。

## 多语言支持

在 `~/.gemini/config/hooks/auto_title.env` 中设置 `AUTO_TITLE_LANG`（同时向后兼容 `ZH_TITLE_LANG`）：

| `AUTO_TITLE_LANG` | 效果 / 目标语言 | 默认最大长度 |
| --- | --- | --- |
| `auto` _(默认)_ | **自动跟随你首条提问的语言**（中文提问生成中文标题，日文提问生成日文标题，法文提问生成法文标题） | 60 字符 |
| `zh` / `zh-CN` | 简体中文 | 28 字符 |
| `zh-TW` / `zh-HK` | 繁體中文 | 28 字符 |
| `ja` | 日语（日本語） | 28 字符 |
| `ko` | 韩语（한국어） | 28 字符 |
| `es` / `fr` / `de` / `pt` / `it` / `vi` / `tr` / `nl` / `pl` / `id` / `en` | 西班牙语、法语、德语、葡萄牙语、意大利语、越南语、土耳其语、荷兰语、波兰语、印尼语、英语 | 60 字符 |
| `ru` / `uk` / `ar` / `fa` / `he` / `hi` / `th` / `el` | 俄语、乌克兰语、阿拉伯语、波斯语、希伯来语、印地语、泰语、希腊语（自动校验目标文字字符集） | 60 字符 |
| _任意自定义语言_ | 直接填写语言名称（如 `Swedish`、`Bahasa Melayu`） | 60 字符 |

### 自定义提示词模板

如果需要固定前缀或自定义标题风格，可设置 `AUTO_TITLE_PROMPT`（支持 `{prompt}` 和 `{lang}` 占位符）：

```env
AUTO_TITLE_LANG=ja
AUTO_TITLE_PROMPT=次のユーザー入力を日本語の簡潔な会話タイトル（8〜16文字）に要約してください。タイトルのみ出力してください：\n{prompt}
```

## 参数与模型预设

脚本优先读取进程环境变量，其次读取 `~/.gemini/config/hooks/auto_title.env`（可通过 `AUTO_TITLE_ENV_FILE` 自定义路径，并向后兼容旧版 `auto_zh_title.env` 与 `ZH_TITLE_*` 变量名）：

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `AUTO_TITLE_LANG` | `auto` | 目标标题语言（`auto`、`zh`、`zh-TW`、`ja`、`ko`、`fr`、`es`、`de` 或任意自定义语言） |
| `AUTO_TITLE_API_KEY` | _(必填)_ | 模型 API Key（也会回退检查 `ZH_TITLE_API_KEY`、`DEEPSEEK_API_KEY`、`OPENAI_API_KEY`） |
| `AUTO_TITLE_BASE_URL` | `https://api.deepseek.com/v1` | 接口地址 |
| `AUTO_TITLE_MODEL` | `deepseek-chat` | 用于总结标题的轻量模型 ID |
| `AUTO_TITLE_API_FORMAT` | `auto` | `auto` / `openai` / `anthropic`（`auto` 会在 URL 含 `anthropic` 时自动切到 Anthropic 格式） |
| `AUTO_TITLE_DISABLE_THINKING` | `true` | Anthropic 格式下自动附带 `"thinking": {"type": "disabled"}`，避免推理模型把 `max_tokens` 全消耗在思考过程里 |
| `AUTO_TITLE_MAX_LEN` | `28`（CJK）/ `60`（其他） | 标题最大字符数（`8`–`120`） |
| `AUTO_TITLE_PROMPT` | _(内置)_ | 可选自定义提示词模板，支持 `{prompt}` 与 `{lang}` |
| `AUTO_TITLE_SAFEGUARD_DELAY` | `5.0` | 防覆盖后台复核等待秒数 |
| `AUTO_TITLE_ENV_FILE` | `~/.gemini/config/hooks/auto_title.env` | 自定义配置文件路径 |

### 常用模型预设

- **DeepSeek V4 Flash（Anthropic 兼容端点，实测约 0.6 秒）**：
  ```env
  AUTO_TITLE_API_KEY=YOUR_API_KEY_HERE
  AUTO_TITLE_BASE_URL=https://api.deepseek.com/anthropic
  AUTO_TITLE_MODEL=deepseek-v4-flash
  AUTO_TITLE_API_FORMAT=anthropic
  AUTO_TITLE_DISABLE_THINKING=true
  ```
- **本地 Ollama**：
  ```env
  AUTO_TITLE_API_KEY=ollama
  AUTO_TITLE_BASE_URL=http://127.0.0.1:11434/v1
  AUTO_TITLE_MODEL=qwen2.5:7b
  AUTO_TITLE_API_FORMAT=openai
  ```

## 测试与排错

- **测试 `SessionStart` 注入输出**：
  ```bash
  echo '{"conversationId":"test-conv"}' | python3 ~/.gemini/config/hooks/auto_title.py
  ```
- **在 Antigravity 会话内测试完整改名流程（`--inline`）**：
  ```bash
  AUTO_TITLE_LANG=ja python3 -c 'import json, os; cid=os.environ["ANTIGRAVITY_CONVERSATION_ID"]; print(json.dumps({"conversationId": cid, "lastUserInput": "テストタイトル"}))' \
    | AUTO_TITLE_LANG=ja python3 ~/.gemini/config/hooks/auto_title.py --inline
  ```
- **查看执行日志**：
  `~/.cache/antigravity-auto-title/hook.log`
- **排查 `hooks.json` 解析失败（macOS）**：
  查看 `~/Library/Logs/Antigravity/language_server.log` 中的 `hooks.go` / `Failed to parse hooks file` 报错。

## 已知限制

- 需要首轮对话具备 `run_command` 工具权限（常规 Agent 模式均支持；无终端工具的纯只读模式会自动跳过）。
- 依赖 Antigravity 的 `SessionStart` Hook（`injectSteps`）与本地 `ConversationService` 接口。

## 卸载

1. 从 `~/.gemini/config/hooks.json` 中删除 `"auto-title"` 字段。
2. 删除 `~/.gemini/config/hooks/auto_title.py`、`~/.gemini/config/hooks/auto_title.env` 以及 `~/.cache/antigravity-auto-title/`。

## 协议

MIT
