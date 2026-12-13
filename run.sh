#!/bin/bash
# Launch LitterBox. Arguments (folders, files or file:// URIs) are passed on.
DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"

if [ ! -x "$DIR/.venv/bin/python3" ]; then
    echo "Virtual environment not found. Creating one..." >&2
    python3 -m venv "$DIR/.venv" || exit 1
    "$DIR/.venv/bin/pip" install -r "$DIR/requirements.txt" || exit 1
fi

# No 'cd': relative paths on the command line must stay relative to the
# caller's working directory.
exec "$DIR/.venv/bin/python3" "$DIR/main.py" "$@"
