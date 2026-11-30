#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG_DIR="${HOME}/.gemini/config"
HOOKS_DIR="${CONFIG_DIR}/hooks"
HOOKS_JSON="${CONFIG_DIR}/hooks.json"
TARGET_SCRIPT="${HOOKS_DIR}/auto_zh_title.py"
TARGET_ENV="${HOOKS_DIR}/auto_zh_title.env"

mkdir -p "${HOOKS_DIR}"

cp "${SCRIPT_DIR}/hooks/auto_zh_title.py" "${TARGET_SCRIPT}"
chmod +x "${TARGET_SCRIPT}"
echo "Installed hook script -> ${TARGET_SCRIPT}"

if [[ ! -f "${TARGET_ENV}" ]]; then
  cp "${SCRIPT_DIR}/.env.example" "${TARGET_ENV}"
  chmod 600 "${TARGET_ENV}"
  echo "Created config template -> ${TARGET_ENV} (please fill in ZH_TITLE_API_KEY)"
else
  echo "Kept existing env file -> ${TARGET_ENV}"
fi

python3 - "${HOOKS_JSON}" "${TARGET_SCRIPT}" <<'PY'
import json
import shutil
import sys
from pathlib import Path

hooks_json = Path(sys.argv[1])
target_script = sys.argv[2]

if hooks_json.exists():
    backup = hooks_json.with_name("hooks.json.bak")
    shutil.copy2(hooks_json, backup)
    data = json.loads(hooks_json.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise SystemExit(f"Expected JSON object in {hooks_json}")
else:
    data = {}

data["auto-zh-title"] = {
    "SessionStart": [
        {
            "type": "command",
            "command": f"python3 {target_script}",
            "timeout": 5,
        }
    ]
}

hooks_json.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print(f"Updated hooks config -> {hooks_json}")
PY

echo "Done! Edit ${TARGET_ENV} with your API key, then start a new Antigravity conversation."
