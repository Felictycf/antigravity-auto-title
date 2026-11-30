[English](README.md) | [简体中文](README_ZH.md)

# antigravity-zh-title

Automatically generate and set concise **Chinese conversation titles** (`annotations.title`) for every new Google Antigravity session — instead of the default English auto-generated titles.

## Why This Exists (Root Causes & Pitfalls)

Google Antigravity currently has no native setting to switch auto-generated sidebar titles to Chinese. Four subtle pitfalls make naive workarounds fail:

1. **`GEMINI.md` global rules don't control titles**
   Even if you instruct the model in `~/.gemini/GEMINI.md` to always respond in Chinese, Antigravity's background service generates `annotations.title` independently in English.
2. **Pure `SessionStart` / `Stop` hooks cannot call `ConversationService` directly**
   Antigravity injects `ANTIGRAVITY_LS_ADDRESS` and `ANTIGRAVITY_CSRF_TOKEN` into the Agent's `run_command` shell environment, **not** into `SessionStart` or `Stop` hook subprocesses (which only receive `ANTIGRAVITY_CONVERSATION_ID`).
3. **Async title race condition**
   Antigravity generates the default English title asynchronously a few seconds after Turn 1 begins. Writing a Chinese title immediately at `t = 0` can be overwritten 2–4 seconds later unless a delayed safeguard re-checks it.
4. **`hooks.json` schema trap**
   `PreToolUse` and `PostToolUse` require grouped `{"matcher": ..., "hooks": [...]}` objects, whereas `SessionStart` and `Stop` require a **flat** array of handler objects (`[{"type": "command", "command": "..."}]`). Wrapping `SessionStart` or `Stop` inside `{"hooks": [...]}` causes Antigravity to reject the entire `hooks.json` file (`Failed to parse hooks file`).

## How It Works

This solution combines a lightweight `SessionStart` hook (`injectSteps`) with a helper script invoked once on Turn 1 inside `run_command` (which does have access to the local `ConversationService` API), plus a 5-second background safeguard:

```mermaid
flowchart LR
    A["New Conversation Starts"] --> B["SessionStart Hook: auto_zh_title.py"]
    B -->|"Already in processed.json"| Z["Return {} (No-op)"]
    B -->|"New session"| C["Inject silent Turn-1 instruction via injectSteps"]
    C --> D["Agent runs --apply-current via run_command"]
    D --> E["Skip if subagent or title already has Chinese"]
    E --> F["Extract first user prompt from transcript.jsonl"]
    F --> G["Call configured LLM (OpenAI / Anthropic / Ollama)"]
    G --> H["ConversationService/UpdateConversation"]
    H --> I["Spawn 5s --ensure-title safeguard"]
```

- **Zero impact on subsequent turns**: Once processed, the conversation ID is recorded in `~/.cache/antigravity-zh-title/processed.json`. Subsequent turns skip immediately.
- **Subagent safe**: Automatically skips child/subagent conversations (`metadata.parentConversationId` non-empty).
- **Secret safe**: Reads your API key from an env var or `~/.gemini/config/hooks/auto_zh_title.env` (`chmod 600`) and passes auth/CSRF headers to `curl` via stdin (`-K -`), keeping secrets out of process `argv` and logs.

## Quick Start

### Option A: Install Script

```bash
git clone https://github.com/Felictycf/antigravity-zh-title.git
cd antigravity-zh-title
./install.sh
```

Then edit `~/.gemini/config/hooks/auto_zh_title.env` and set `ZH_TITLE_API_KEY`:

```bash
# DeepSeek OpenAI-compatible (default)
ZH_TITLE_API_KEY=YOUR_API_KEY_HERE
ZH_TITLE_BASE_URL=https://api.deepseek.com/v1
ZH_TITLE_MODEL=deepseek-chat
ZH_TITLE_API_FORMAT=openai
```

Start a new Antigravity conversation and send a message — within a few seconds, the sidebar title will update to Chinese.

### Option B: Manual Installation

1. Copy `hooks/auto_zh_title.py` to `~/.gemini/config/hooks/auto_zh_title.py` and make it executable:

   ```bash
   mkdir -p ~/.gemini/config/hooks
   cp hooks/auto_zh_title.py ~/.gemini/config/hooks/auto_zh_title.py
   chmod +x ~/.gemini/config/hooks/auto_zh_title.py
   ```

2. Copy `.env.example` to `~/.gemini/config/hooks/auto_zh_title.env` (`chmod 600`) and fill in your API key.

3. Add `"auto-zh-title"` to `~/.gemini/config/hooks.json` (see `hooks.example.json`):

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

   > **Note**: Make sure every `SessionStart` and `Stop` entry in your `hooks.json` uses a flat handler array (not nested inside `{"hooks": [...]}`), otherwise Antigravity will fail to parse `hooks.json`.

## Configuration Reference

Settings are loaded from process environment variables first, falling back to `~/.gemini/config/hooks/auto_zh_title.env` (or `ZH_TITLE_ENV_FILE`):

| Variable | Default | Description |
| --- | --- | --- |
| `ZH_TITLE_API_KEY` | _(required)_ | API key for title generation (also checks `DEEPSEEK_API_KEY`, `OPENAI_API_KEY`) |
| `ZH_TITLE_BASE_URL` | `https://api.deepseek.com/v1` | API base URL |
| `ZH_TITLE_MODEL` | `deepseek-chat` | Model ID used to summarize the first prompt |
| `ZH_TITLE_API_FORMAT` | `auto` | `auto`, `openai`, or `anthropic` (`auto` picks `anthropic` when `"anthropic"` appears in `ZH_TITLE_BASE_URL`) |
| `ZH_TITLE_DISABLE_THINKING` | `true` | Sends `"thinking": {"type": "disabled"}` for Anthropic-format reasoning models (avoids burning `max_tokens` on thinking) |
| `ZH_TITLE_SAFEGUARD_DELAY` | `5.0` | Seconds before `--ensure-title` checks that the Chinese title wasn't overwritten |
| `ZH_TITLE_ENV_FILE` | `~/.gemini/config/hooks/auto_zh_title.env` | Custom path to the env file |

### Presets

- **DeepSeek V4 Flash (Anthropic endpoint, ~0.6s)**:
  ```env
  ZH_TITLE_API_KEY=YOUR_API_KEY_HERE
  ZH_TITLE_BASE_URL=https://api.deepseek.com/anthropic
  ZH_TITLE_MODEL=deepseek-v4-flash
  ZH_TITLE_API_FORMAT=anthropic
  ZH_TITLE_DISABLE_THINKING=true
  ```
- **Local Ollama**:
  ```env
  ZH_TITLE_API_KEY=ollama
  ZH_TITLE_BASE_URL=http://127.0.0.1:11434/v1
  ZH_TITLE_MODEL=qwen2.5:7b
  ZH_TITLE_API_FORMAT=openai
  ```

## Testing & Troubleshooting

- **Test `SessionStart` output locally**:
  ```bash
  echo '{"conversationId":"test-conv"}' | python3 ~/.gemini/config/hooks/auto_zh_title.py
  ```
- **Test full rename inside an Antigravity agent shell (`--inline`)**:
  ```bash
  python3 -c 'import json, os; cid=os.environ["ANTIGRAVITY_CONVERSATION_ID"]; print(json.dumps({"conversationId": cid, "lastUserInput": "测试中文会话标题"}))' \
    | python3 ~/.gemini/config/hooks/auto_zh_title.py --inline
  ```
- **Check execution logs**:
  `~/.cache/antigravity-zh-title/hook.log`
- **Check Antigravity hook parsing errors**:
  - macOS: `~/Library/Logs/Antigravity/language_server.log` (search for `hooks.go` or `Failed to parse hooks file`)

## Limitations

- Requires the conversation to have `run_command` available on Turn 1 (standard Agent conversations have it; read-only modes without shell execution will skip renaming).
- Relies on Antigravity's `SessionStart` hook (`injectSteps`) and local `ConversationService` endpoint.

## Uninstall

1. Remove the `"auto-zh-title"` block from `~/.gemini/config/hooks.json`.
2. Delete `~/.gemini/config/hooks/auto_zh_title.py`, `~/.gemini/config/hooks/auto_zh_title.env`, and `~/.cache/antigravity-zh-title/`.

## License

MIT
