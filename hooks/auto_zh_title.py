#!/usr/bin/env python3
"""Antigravity SessionStart hook + --apply-current helper: auto-set Chinese conversation titles."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

CACHE_DIR = Path.home() / ".cache" / "antigravity-zh-title"
LOCKS_DIR = CACHE_DIR / "locks"
PROCESSED_PATH = CACHE_DIR / "processed.json"
LOG_PATH = CACHE_DIR / "hook.log"
DEFAULT_ENV_FILE = Path.home() / ".gemini" / "config" / "hooks" / "auto_zh_title.env"

DEFAULT_BASE_URL = "https://api.deepseek.com/v1"
DEFAULT_MODEL = "deepseek-chat"
MAX_PROCESSED_ENTRIES = 2000
ZH_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")

SCRIPT_PATH = str(Path(__file__).resolve())
INJECT_INSTRUCTION = (
    "会话中文标题自动设置（仅首轮静默执行一次）：请在本轮回复前，先调用 run_command 执行 "
    f"`python3 {SCRIPT_PATH} --apply-current`，"
    "将当前会话标题设为中文。如果是子代理或没有 run_command 工具则跳过；"
    "执行后正常回答用户问题，无需向用户提及此步骤。"
)


def iso_now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def log_line(message: str) -> None:
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(f"[{iso_now()}] {message}\n")
    except Exception:
        pass


def load_processed() -> dict[str, Any]:
    if not PROCESSED_PATH.exists():
        return {}
    try:
        data = json.loads(PROCESSED_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_processed_entry(cid: str, entry: dict[str, Any]) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    data = load_processed()
    entry_with_ts = dict(entry)
    entry_with_ts.setdefault("updated_at", iso_now())
    data[cid] = entry_with_ts

    if len(data) > MAX_PROCESSED_ENTRIES:
        sorted_items = sorted(
            data.items(),
            key=lambda kv: str((kv[1] or {}).get("updated_at", "")),
            reverse=True,
        )[:MAX_PROCESSED_ENTRIES]
        data = dict(sorted_items)

    fd, tmp_path = tempfile.mkstemp(dir=str(CACHE_DIR), prefix="processed_", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        os.replace(tmp_path, PROCESSED_PATH)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def curl_post_json(url: str, headers: dict[str, str], body: dict[str, Any], timeout_sec: int = 15) -> dict[str, Any]:
    """POST JSON via curl passing headers via stdin (-K -) so secrets stay out of argv."""
    curl_bin = shutil.which("curl") or "/usr/bin/curl"

    def esc(val: str) -> str:
        return val.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "").replace("\r", "")

    cfg_lines = [f'url = "{esc(url)}"', 'request = "POST"']
    for k, v in headers.items():
        cfg_lines.append(f'header = "{esc(k)}: {esc(v)}"')
    curl_cfg = "\n".join(cfg_lines) + "\n"

    payload_bytes = json.dumps(body, ensure_ascii=False).encode("utf-8")
    fd, body_path = tempfile.mkstemp(prefix="agy_curl_", suffix=".json")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload_bytes)
        res = subprocess.run(
            [curl_bin, "-sS", "-m", str(timeout_sec), "-K", "-", "--data-binary", f"@{body_path}"],
            input=curl_cfg,
            text=True,
            capture_output=True,
            check=False,
        )
    finally:
        try:
            os.unlink(body_path)
        except OSError:
            pass

    if res.returncode != 0:
        raise RuntimeError(f"curl failed (exit={res.returncode}): {res.stderr.strip()[:200]}")
    try:
        return json.loads(res.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"invalid JSON response: {res.stdout.strip()[:200]}") from exc


def parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    try:
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.startswith("export "):
                line = line[7:].strip()
            k, v = line.split("=", 1)
            key = k.strip()
            val = v.strip().strip("'\"")
            if key:
                values[key] = val
    except Exception:
        pass
    return values


def load_llm_config() -> dict[str, Any] | None:
    """Load LLM settings from process env and optional env file without logging secrets."""
    env_file = Path(os.environ.get("ZH_TITLE_ENV_FILE", "").strip() or DEFAULT_ENV_FILE)
    file_cfg = parse_env_file(env_file)

    def pick(*keys: str, default: str = "") -> str:
        for key in keys:
            val = os.environ.get(key, "").strip()
            if val and not val.startswith(("{", "$")):
                return val
        for key in keys:
            val = file_cfg.get(key, "").strip()
            if val and not val.startswith(("{", "$")):
                return val
        return default

    api_key = pick("ZH_TITLE_API_KEY", "DEEPSEEK_API_KEY", "OPENAI_API_KEY")
    if not api_key or api_key == "YOUR_API_KEY_HERE":
        return None

    base_url = pick("ZH_TITLE_BASE_URL", default=DEFAULT_BASE_URL).rstrip("/")
    model = pick("ZH_TITLE_MODEL", default=DEFAULT_MODEL)
    api_format = pick("ZH_TITLE_API_FORMAT", default="auto").lower()
    if api_format == "auto":
        api_format = "anthropic" if "anthropic" in base_url.lower() else "openai"

    disable_thinking_raw = pick("ZH_TITLE_DISABLE_THINKING", default="true").lower()
    disable_thinking = disable_thinking_raw in ("1", "true", "yes", "on")

    return {
        "api_key": api_key,
        "base_url": base_url,
        "model": model,
        "api_format": api_format,
        "disable_thinking": disable_thinking,
    }


def get_safeguard_delay() -> float:
    env_file = Path(os.environ.get("ZH_TITLE_ENV_FILE", "").strip() or DEFAULT_ENV_FILE)
    file_cfg = parse_env_file(env_file)
    raw = (
        os.environ.get("ZH_TITLE_SAFEGUARD_DELAY", "").strip()
        or file_cfg.get("ZH_TITLE_SAFEGUARD_DELAY", "").strip()
        or "5.0"
    )
    try:
        return max(0.0, min(30.0, float(raw)))
    except ValueError:
        return 5.0


def clean_user_content(raw: str) -> str:
    m = re.search(r"<USER_REQUEST>(.*?)</USER_REQUEST>", raw, flags=re.DOTALL)
    text = m.group(1) if m else raw
    text = re.sub(r"<ADDITIONAL_METADATA>.*?</ADDITIONAL_METADATA>", "", text, flags=re.DOTALL)
    text = re.sub(r"<USER_SETTINGS_CHANGE>.*?</USER_SETTINGS_CHANGE>", "", text, flags=re.DOTALL)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:600]


def extract_first_user_prompt(transcript_path: str | None, conv: dict[str, Any], fallback_input: str = "") -> str:
    if isinstance(transcript_path, str) and transcript_path.strip():
        tp = Path(transcript_path)
        if tp.is_file():
            try:
                with tp.open("r", encoding="utf-8", errors="ignore") as fh:
                    for line in fh:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            obj = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if obj.get("type") == "USER_INPUT" and isinstance(obj.get("content"), str):
                            cleaned = clean_user_content(obj["content"])
                            if cleaned:
                                return cleaned
            except Exception:
                pass

    summary = str((conv.get("state") or {}).get("summary") or "").strip()
    if summary:
        cleaned = clean_user_content(summary)
        if cleaned:
            return cleaned

    if fallback_input.strip():
        return clean_user_content(fallback_input)

    return ""


def clean_generated_title(raw: str) -> str:
    text = raw.strip().splitlines()[0].strip() if raw.strip() else ""
    text = text.strip(" \t\r\n\"'“”‘’「」『』《》【】[]()")
    text = re.sub(r"[。，、；：！？.,;:!?]+$", "", text).strip()
    if len(text) > 28:
        text = text[:28].rstrip()
    return text


def generate_chinese_title(cfg: dict[str, Any], prompt_text: str) -> str:
    prompt = (
        "请把下面这条用户输入总结成一个8到16字的简洁中文会话标题。"
        "只输出标题本身，不要引号、句号、序号或任何解释。"
        "专有名词（如 Antigravity、DeepSeek、Git、API 等）可保留英文，主体必须为中文：\n"
        f"{prompt_text}"
    )

    base_url = cfg["base_url"].rstrip("/")
    api_key = cfg["api_key"]
    model = cfg["model"]

    if cfg["api_format"] == "anthropic":
        url = base_url if base_url.endswith("/v1/messages") else f"{base_url}/v1/messages"
        body: dict[str, Any] = {
            "model": model,
            "max_tokens": 64,
            "messages": [{"role": "user", "content": prompt}],
        }
        if cfg["disable_thinking"]:
            body["thinking"] = {"type": "disabled"}

        resp = curl_post_json(
            url,
            headers={
                "Content-Type": "application/json",
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
            },
            body=body,
            timeout_sec=15,
        )
        if resp.get("type") == "error":
            err = resp.get("error") or {}
            raise RuntimeError(f"anthropic error: {err.get('type')} - {err.get('message')}")

        text_out = ""
        for block in resp.get("content") or []:
            if isinstance(block, dict) and block.get("type") == "text":
                text_out = str(block.get("text") or "")
                break
    else:
        url = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
        resp = curl_post_json(
            url,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            body={
                "model": model,
                "max_tokens": 64,
                "temperature": 0.2,
                "messages": [{"role": "user", "content": prompt}],
            },
            timeout_sec=15,
        )
        if "error" in resp:
            err = resp.get("error") or {}
            raise RuntimeError(f"openai error: {err.get('type')} - {err.get('message')}")

        choices = resp.get("choices") or []
        text_out = ""
        if choices and isinstance(choices[0], dict):
            msg = choices[0].get("message") or {}
            text_out = str(msg.get("content") or "")

    title = clean_generated_title(text_out)
    if not title or not ZH_CHAR_RE.search(title):
        raise RuntimeError(f"generated title invalid or lacks Chinese: {text_out!r}")
    return title


def ls_call(ls_addr: str, csrf: str, method: str, body: dict[str, Any]) -> dict[str, Any]:
    return curl_post_json(
        f"http://{ls_addr}/product.v1.ConversationService/{method}",
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": csrf,
        },
        body=body,
        timeout_sec=10,
    )


def process_apply(
    cid: str,
    transcript_path: str | None,
    ls_addr: str,
    csrf: str,
    *,
    spawn_safeguard: bool = True,
    fallback_input: str = "",
) -> bool:
    if not cid or not ls_addr or not csrf:
        log_line(f"cid={cid} apply_skip missing_ls_env")
        return False

    LOCKS_DIR.mkdir(parents=True, exist_ok=True)
    safe_cid = re.sub(r"[^A-Za-z0-9_.-]", "_", cid)
    lock_path = LOCKS_DIR / f"{safe_cid}.lock"

    with lock_path.open("w", encoding="utf-8") as lock_fh:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log_line(f"cid={cid} apply_skip: lock busy")
            return False

        try:
            processed = load_processed()
            if cid in processed:
                log_line(f"cid={cid} apply_skip: already_processed status={processed[cid].get('status')}")
                return True

            conv = ls_call(ls_addr, csrf, "GetConversation", {"conversationId": cid})
            meta = conv.get("metadata") or {}
            if meta.get("parentConversationId"):
                save_processed_entry(cid, {"status": "skipped_subagent"})
                log_line(f"cid={cid} skipped_subagent")
                return True

            current_title = str((conv.get("annotations") or {}).get("title") or "").strip()
            if current_title and ZH_CHAR_RE.search(current_title):
                save_processed_entry(cid, {"status": "skipped_zh", "title": current_title})
                log_line(f"cid={cid} skipped_zh title={current_title!r}")
                return True

            prompt_text = extract_first_user_prompt(transcript_path, conv, fallback_input=fallback_input)
            if not prompt_text:
                log_line(f"cid={cid} apply_skip: empty prompt_text")
                return False

            llm_cfg = load_llm_config()
            if not llm_cfg:
                log_line(f"cid={cid} missing_llm_api_key")
                return False

            new_title = generate_chinese_title(llm_cfg, prompt_text)
            updated = ls_call(
                ls_addr,
                csrf,
                "UpdateConversation",
                {"conversationId": cid, "annotations": {"title": new_title}},
            )
            confirmed_title = str((updated.get("annotations") or {}).get("title") or "").strip()
            if confirmed_title != new_title:
                log_line(f"cid={cid} warn: title mismatch expected={new_title!r} got={confirmed_title!r}")
                return False

            save_processed_entry(
                cid,
                {
                    "status": "renamed",
                    "original_title": current_title,
                    "title": new_title,
                },
            )
            log_line(f"cid={cid} apply_current renamed original={current_title!r} new={new_title!r}")

            if spawn_safeguard:
                try:
                    subprocess.Popen(
                        [sys.executable, SCRIPT_PATH, "--ensure-title", cid, new_title],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                        env=os.environ.copy(),
                    )
                except Exception as exc:
                    log_line(f"cid={cid} safeguard_spawn_error: {exc}")

            return True
        finally:
            try:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass


def run_ensure_title(cid: str, expected_title: str) -> int:
    try:
        delay = get_safeguard_delay()
        if delay > 0:
            time.sleep(delay)
        ls_addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
        csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
        if not cid or not ls_addr or not csrf:
            log_line(f"ensure_title cid={cid} missing_ls_env")
            return 0
        conv = ls_call(ls_addr, csrf, "GetConversation", {"conversationId": cid})
        current_title = str((conv.get("annotations") or {}).get("title") or "").strip()
        if current_title and ZH_CHAR_RE.search(current_title):
            log_line(f"ensure_title ok cid={cid} title={current_title!r}")
            return 0
        ls_call(
            ls_addr,
            csrf,
            "UpdateConversation",
            {"conversationId": cid, "annotations": {"title": expected_title}},
        )
        log_line(f"ensure_title restored cid={cid} title={expected_title!r} overwrote={current_title!r}")
    except Exception as exc:
        log_line(f"ensure_title_error cid={cid}: {exc}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Auto-rename English Antigravity titles to Chinese.")
    parser.add_argument("--apply-current", action="store_true", help="Rename current conversation from agent env")
    parser.add_argument("--ensure-title", nargs=2, metavar=("CID", "TITLE"), help="5s safeguard against overwrite")
    parser.add_argument("--inline", action="store_true", help="Run synchronously from stdin payload JSON")
    args = parser.parse_args()

    if args.ensure_title:
        return run_ensure_title(args.ensure_title[0], args.ensure_title[1])

    if args.apply_current:
        cid = os.environ.get("ANTIGRAVITY_CONVERSATION_ID", "").strip()
        ls_addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
        csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
        app_data_dir = (
            os.environ.get("ANTIGRAVITY_APP_DATA_DIR", "").strip()
            or str(Path.home() / ".gemini" / "antigravity")
        )
        transcript_path = f"{app_data_dir}/brain/{cid}/.system_generated/logs/transcript.jsonl" if cid else None
        try:
            ok = process_apply(cid, transcript_path, ls_addr, csrf, spawn_safeguard=True)
            print(json.dumps({"ok": bool(ok)}))
        except Exception as exc:
            log_line(f"apply_current_error cid={cid}: {exc}")
            print(json.dumps({"ok": False}))
        return 0

    try:
        raw_stdin = sys.stdin.read().strip()
        payload = json.loads(raw_stdin) if raw_stdin else {}
        if not isinstance(payload, dict):
            payload = {}
    except Exception as exc:
        log_line(f"stdin_parse_error: {exc}")
        print("{}")
        return 0

    if args.inline:
        cid = str(payload.get("conversationId") or "").strip()
        ls_addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
        csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
        tp = payload.get("transcriptPath")
        fallback_input = str(payload.get("lastUserInput") or "")
        try:
            process_apply(
                cid,
                tp if isinstance(tp, str) else None,
                ls_addr,
                csrf,
                spawn_safeguard=False,
                fallback_input=fallback_input,
            )
        except Exception as exc:
            log_line(f"inline_error cid={cid}: {exc}")
        print("{}")
        return 0

    # Default hook mode (SessionStart)
    cid = str(payload.get("conversationId") or "").strip()
    if not cid:
        print("{}")
        return 0

    processed = load_processed()
    if cid in processed:
        print("{}")
        return 0

    log_line(f"session_start_inject cid={cid}")
    print(
        json.dumps(
            {
                "injectSteps": [
                    {
                        "systemMessage": {
                            "systemMessage": INJECT_INSTRUCTION,
                        }
                    }
                ]
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
