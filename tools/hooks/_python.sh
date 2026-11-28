#!/bin/sh
# finds a Python for the git hooks: the project's own .venv first
for p in ".venv/Scripts/python.exe" ".venv/bin/python" "python" "py -3" "python3"; do
  if $p -c "import sys" >/dev/null 2>&1; then echo "$p"; exit 0; fi
done
exit 1
