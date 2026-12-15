#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
python3 -m unittest discover -s tests -p 'test_*.py'
node --test tests/*.test.mjs
shellcheck -S warning defaults/scripts/*.sh scripts/*.sh
