#!/usr/bin/env bash
# shared lint checks — used by both dev and mirror CI pipelines.
# any changes here apply to both repos on next sync.
set -euo pipefail

echo "--- syntax check ---"
python -m py_compile seekr.py

echo "--- AST parse ---"
python -c "import ast; ast.parse(open('seekr.py').read()); print('OK')"

echo "--- ruff lint ---"
ruff check --select E,F --ignore E501,E402 seekr.py

echo "--- secret scan ---"
detect-secrets scan seekr.py setup.ps1 README.md LICENSE > /tmp/secrets.json
if python3 -c "
import json, sys
results = json.load(open('/tmp/secrets.json')).get('results', {})
found = any(results.values())
if found:
    for f, secrets in results.items():
        for s in secrets:
            print(f\"  {f}:{s['line_number']} — {s['type']}\", file=sys.stderr)
sys.exit(1 if found else 0)
"; then
  echo "no secrets detected"
else
  echo "SECRETS FOUND — see above" >&2
  exit 1
fi
