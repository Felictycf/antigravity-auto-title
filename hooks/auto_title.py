#!/usr/bin/env python3
"""Antigravity SessionStart hook + --apply-current helper: auto-set multi-language conversation titles."""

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

CACHE_DIR = Path.home() / ".cache" / "antigravity-auto-title"
LOCKS_DIR = CACHE_DIR / "locks"
PROCESSED_PATH = CACHE_DIR / "processed.json"
LOG_PATH = CACHE_DIR / "hook.log"
DEFAULT_ENV_FILE = Path.home() / ".gemini" / "config" / "hooks" / "auto_title.env"
LEGACY_ENV_FILE = Path.home() / ".gemini" / "config" / "hooks" / "auto_zh_title.env"

DEFAULT_BASE_URL = "https://api.deepseek.com/v1"
DEFAULT_MODEL = "deepseek-chat"
DEFAULT_LANG = "auto"
MAX_PROCESSED_ENTRIES = 2000

CJK_RE = re.compile(r"[\u4e00-\u9fff]")
JA_RE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")
JA_KANA_RE = re.compile(r"[\u3040-\u30ff]")
KO_RE = re.compile(r"[\uac00-\ud7af\u1100-\u11ff\u3130-\u318f]")
CYRILLIC_RE = re.compile(r"[\u0400-\u04ff]")
ARABIC_RE = re.compile(r"[\u0600-\u06ff]")
HEBREW_RE = re.compile(r"[\u0590-\u05ff]")
DEVANAGARI_RE = re.compile(r"[\u0900-\u097f]")
THAI_RE = re.compile(r"[\u0e00-\u0e7f]")
GREEK_RE = re.compile(r"[\u0370-\u03ff]")

LANG_SPECS: dict[str, dict[str, Any]] = {
    "auto": {"label": "Auto (match user prompt language)", "is_cjk": False, "script_re": None, "default_max_len": 60},
    "zh": {"label": "Simplified Chinese (简体中文)", "is_cjk": True, "script_re": CJK_RE, "default_max_len": 28},
    "zh-cn": {"label": "Simplified Chinese (简体中文)", "is_cjk": True, "script_re": CJK_RE, "default_max_len": 28},
    "zh-tw": {"label": "Traditional Chinese (繁體中文)", "is_cjk": True, "script_re": CJK_RE, "default_max_len": 28},
    "zh-hk": {"label": "Traditional Chinese (繁體中文)", "is_cjk": True, "script_re": CJK_RE, "default_max_len": 28},
    "ja": {"label": "Japanese (日本語)", "is_cjk": True, "script_re": JA_RE, "default_max_len": 28},
    "ko": {"label": "Korean (한국어)", "is_cjk": True, "script_re": KO_RE, "default_max_len": 28},
    "ru": {"label": "Russian (Русский)", "is_cjk": False, "script_re": CYRILLIC_RE, "default_max_len": 60},
    "uk": {"label": "Ukrainian (Українська)", "is_cjk": False, "script_re": CYRILLIC_RE, "default_max_len": 60},
    "ar": {"label": "Arabic (العربية)", "is_cjk": False, "script_re": ARABIC_RE, "default_max_len": 60},
    "fa": {"label": "Persian (فارسی)", "is_cjk": False, "script_re": ARABIC_RE, "default_max_len": 60},
    "he": {"label": "Hebrew (עברית)", "is_cjk": False, "script_re": HEBREW_RE, "default_max_len": 60},
    "hi": {"label": "Hindi (हिन्दी)", "is_cjk": False, "script_re": DEVANAGARI_RE, "default_max_len": 60},
    "th": {"label": "Thai (ไทย)", "is_cjk": False, "script_re": THAI_RE, "default_max_len": 60},
    "el": {"label": "Greek (Ελληνικά)", "is_cjk": False, "script_re": GREEK_RE, "default_max_len": 60},
    "en": {"label": "English", "is_cjk": False, "script_re": None, "default_max_len": 60},
    "es": {"label": "Spanish (Español)", "is_cjk": False, "script_re": None, "default_max_len": 60},
    "fr": {"label": "French (Français)", "is_cjk": False, "script_re": None, "default_max_len": 60},
    "de": {"label": "German (Deutsch)", "is_cjk": False, "script_re": None, "default_max_len": 60},
    "pt": {"label": "Portuguese (Português)", "is_cjk": False, "script_re": None, "default_max_len": 60},
    "it": {"label": "Italian (Italiano)", "is_cjk": False, "script_re": None, "default_max_len": 60},
    "vi": {"label": "Vietnamese (Tiếng Việt)", "is_cjk": False, "script_re": None, "default_max_len": 60},
    "tr": {"label": "Turkish (Türkçe)", "is_cjk": False, "script_re": None, "default_max_len": 60},
    "nl": {"label": "Dutch (Nederlands)", "is_cjk": False, "script_re": None, "default_max_len": 60},
    "pl": {"label": "Polish (Polski)", "is_cjk": False, "script_re": None, "default_max_len": 60},
    "id": {"label": "Indonesian (Bahasa Indonesia)", "is_cjk": False, "script_re": None, "default_max_len": 60},
}

SCRIPT_PATH = str(Path(__file__).resolve())
INJECT_INSTRUCTION = (
    "Silent one-time Turn-1 setup: before replying, call run_command to execute "
    f"`python3 {SCRIPT_PATH} --apply-current` "
    "to set this conversation's title in the user's preferred language. "
    "Skip if running as a subagent or if run_command is unavailable, "
    "then answer the user normally without mentioning this step."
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


def _resolve_env_file() -> Path:
    explicit = os.environ.get("AUTO_TITLE_ENV_FILE", "").strip() or os.environ.get("ZH_TITLE_ENV_FILE", "").strip()
    if explicit:
        return Path(explicit)
    if DEFAULT_ENV_FILE.is_file():
        return DEFAULT_ENV_FILE
    if LEGACY_ENV_FILE.is_file():
        return LEGACY_ENV_FILE
    return DEFAULT_ENV_FILE


def _pick_setting(*keys: str, default: str = "") -> str:
    file_cfg = parse_env_file(_resolve_env_file())
    for key in keys:
        val = os.environ.get(key, "").strip()
        if val and not val.startswith(("{", "$")):
            return val
    for key in keys:
        val = file_cfg.get(key, "").strip()
        if val and not val.startswith(("{", "$")):
            return val
    return default


def resolve_lang_spec(lang_raw: str) -> dict[str, Any]:
    raw = (lang_raw or DEFAULT_LANG).strip() or DEFAULT_LANG
    norm = raw.lower().replace("_", "-")
    if norm in LANG_SPECS:
        spec = dict(LANG_SPECS[norm])
        spec["code"] = norm
        return spec
    return {
        "code": norm,
        "label": raw,
        "is_cjk": False,
        "script_re": None,
        "default_max_len": 60,
    }


def detect_non_latin_script(text: str) -> re.Pattern[str] | None:
    if JA_KANA_RE.search(text):
        return JA_RE
    if KO_RE.search(text):
        return KO_RE
    if CJK_RE.search(text):
        return CJK_RE
    if CYRILLIC_RE.search(text):
        return CYRILLIC_RE
    if ARABIC_RE.search(text):
        return ARABIC_RE
    if HEBREW_RE.search(text):
        return HEBREW_RE
    if DEVANAGARI_RE.search(text):
        return DEVANAGARI_RE
    if THAI_RE.search(text):
        return THAI_RE
    if GREEK_RE.search(text):
        return GREEK_RE
    return None


def should_skip_existing_title(current_title: str, lang_spec: dict[str, Any], prompt_text: str) -> bool:
    if not current_title:
        return False
    if lang_spec["code"] == "auto":
        detected = detect_non_latin_script(prompt_text)
        return bool(detected and detected.search(current_title))
    script_re = lang_spec.get("script_re")
    if script_re is not None:
        return bool(script_re.search(current_title))
    return False


def load_llm_config() -> dict[str, Any] | None:
    """Load LLM and language settings without logging secrets."""
    api_key = _pick_setting("AUTO_TITLE_API_KEY", "ZH_TITLE_API_KEY", "DEEPSEEK_API_KEY", "OPENAI_API_KEY")
    if not api_key or api_key == "YOUR_API_KEY_HERE":
        return None

    base_url = _pick_setting("AUTO_TITLE_BASE_URL", "ZH_TITLE_BASE_URL", default=DEFAULT_BASE_URL).rstrip("/")
    model = _pick_setting("AUTO_TITLE_MODEL", "ZH_TITLE_MODEL", default=DEFAULT_MODEL)
    api_format = _pick_setting("AUTO_TITLE_API_FORMAT", "ZH_TITLE_API_FORMAT", default="auto").lower()
    if api_format == "auto":
        api_format = "anthropic" if "anthropic" in base_url.lower() else "openai"

    disable_thinking_raw = _pick_setting(
        "AUTO_TITLE_DISABLE_THINKING", "ZH_TITLE_DISABLE_THINKING", default="true"
    ).lower()
    disable_thinking = disable_thinking_raw in ("1", "true", "yes", "on")

    lang_spec = resolve_lang_spec(_pick_setting("AUTO_TITLE_LANG", "ZH_TITLE_LANG", default=DEFAULT_LANG))
    custom_prompt = _pick_setting("AUTO_TITLE_PROMPT", "ZH_TITLE_PROMPT", default="")

    max_len_raw = _pick_setting("AUTO_TITLE_MAX_LEN", "ZH_TITLE_MAX_LEN", default="")
    max_len = int(lang_spec["default_max_len"])
    if max_len_raw:
        try:
            max_len = max(8, min(120, int(max_len_raw)))
        except ValueError:
            pass

    return {
        "api_key": api_key,
        "base_url": base_url,
        "model": model,
        "api_format": api_format,
        "disable_thinking": disable_thinking,
        "lang_spec": lang_spec,
        "custom_prompt": custom_prompt,
        "max_len": max_len,
    }


def get_safeguard_delay() -> float:
    raw = _pick_setting("AUTO_TITLE_SAFEGUARD_DELAY", "ZH_TITLE_SAFEGUARD_DELAY", default="5.0")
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


def clean_generated_title(raw: str, max_len: int = 60) -> str:
    text = raw.strip().splitlines()[0].strip() if raw.strip() else ""
    text = text.strip(" \t\r\n\"'“”‘’「」『』《》【】[]()")
    text = re.sub(r"[。，、；：！？.,;:!?]+$", "", text).strip()
    if len(text) > max_len:
        truncated = text[:max_len]
        if " " in truncated:
            last_space = truncated.rfind(" ")
            if last_space >= max_len // 2:
                truncated = truncated[:last_space]
        text = truncated.rstrip()
    return text


def build_title_prompt(lang_spec: dict[str, Any], prompt_text: str, custom_prompt: str = "") -> str:
    if custom_prompt.strip():
        rendered = custom_prompt.replace("{lang}", str(lang_spec["label"]))
        if "{prompt}" in rendered:
            return rendered.replace("{prompt}", prompt_text)
        return f"{rendered.rstrip()}\n{prompt_text}"

    if lang_spec["code"] == "auto":
        return (
            "Summarize the user's message below into a concise conversation title "
            "in the exact same language as the user's message "
            "(8-16 characters for CJK languages, or 3-8 words for alphabetic languages). "
            "Output ONLY the title itself without quotes, trailing punctuation, numbering, or explanations:\n"
            f"{prompt_text}"
        )

    length_hint = "8-16 characters" if lang_spec["is_cjk"] else "3-8 words"
    return (
        f"Summarize the user's message below into a concise conversation title in {lang_spec['label']} "
        f"({length_hint}). "
        "Keep proper nouns/technical terms (e.g., Antigravity, DeepSeek, Git, API) as-is when appropriate, "
        f"while writing the main title in {lang_spec['label']}. "
        "Output ONLY the title itself without quotes, trailing punctuation, numbering, or explanations:\n"
        f"{prompt_text}"
    )


def generate_title(cfg: dict[str, Any], prompt_text: str) -> str:
    lang_spec = cfg["lang_spec"]
    prompt = build_title_prompt(lang_spec, prompt_text, cfg.get("custom_prompt", ""))

    base_url = cfg["base_url"].rstrip("/")
    api_key = cfg["api_key"]
    model = cfg["model"]

    if cfg["api_format"] == "anthropic":
        url = base_url if base_url.endswith("/v1/messages") else f"{base_url}/v1/messages"
        body: dict[str, Any] = {
            "model": model,
            "max_tokens": 96,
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
                "max_tokens": 96,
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

    title = clean_generated_title(text_out, max_len=cfg["max_len"])
    if not title:
        raise RuntimeError(f"generated title is empty: {text_out!r}")

    script_re = lang_spec.get("script_re")
    if script_re is not None and not script_re.search(title):
        raise RuntimeError(f"generated title does not match target script ({lang_spec['code']}): {text_out!r}")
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

            llm_cfg = load_llm_config()
            if not llm_cfg:
                log_line(f"cid={cid} missing_llm_api_key")
                return False

            conv = ls_call(ls_addr, csrf, "GetConversation", {"conversationId": cid})
            meta = conv.get("metadata") or {}
            if meta.get("parentConversationId"):
                save_processed_entry(cid, {"status": "skipped_subagent"})
                log_line(f"cid={cid} skipped_subagent")
                return True

            prompt_text = extract_first_user_prompt(transcript_path, conv, fallback_input=fallback_input)
            if not prompt_text:
                log_line(f"cid={cid} apply_skip: empty prompt_text")
                return False

            current_title = str((conv.get("annotations") or {}).get("title") or "").strip()
            lang_spec = llm_cfg["lang_spec"]
            if should_skip_existing_title(current_title, lang_spec, prompt_text):
                save_processed_entry(
                    cid,
                    {"status": "skipped_target_lang", "lang": lang_spec["code"], "title": current_title},
                )
                log_line(f"cid={cid} skipped_target_lang lang={lang_spec['code']} title={current_title!r}")
                return True

            new_title = generate_title(llm_cfg, prompt_text)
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
                    "lang": lang_spec["code"],
                    "original_title": current_title,
                    "title": new_title,
                },
            )
            log_line(
                f"cid={cid} apply_current renamed lang={lang_spec['code']} "
                f"original={current_title!r} new={new_title!r}"
            )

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
        if current_title == expected_title:
            log_line(f"ensure_title ok cid={cid} title={current_title!r}")
            return 0

        lang_spec = resolve_lang_spec(_pick_setting("AUTO_TITLE_LANG", "ZH_TITLE_LANG", default=DEFAULT_LANG))
        script_re = lang_spec.get("script_re")
        if current_title and script_re is not None and script_re.search(current_title):
            log_line(f"ensure_title ok_script cid={cid} title={current_title!r}")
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
    parser = argparse.ArgumentParser(description="Auto-rename Antigravity conversation titles in any language.")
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
