#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
if [[ -z "${PYTHON:-}" ]]; then
    if [[ -n "${VIRTUAL_ENV:-}" && -x "${VIRTUAL_ENV}/bin/python" ]]; then
        PYTHON="${VIRTUAL_ENV}/bin/python"
    elif [[ -x web/venv/bin/python ]]; then
        PYTHON=web/venv/bin/python
    else
        PYTHON=python3
    fi
fi
export PYTHONPATH="src${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONDONTWRITEBYTECODE=1
"$PYTHON" -m unittest discover -s web/tests -p 'test_*.py'
"$PYTHON" -m unittest discover -s tests -p 'test_jm_deduplicate.py'
node --test --test-reporter=dot web/tests/*.test.cjs
