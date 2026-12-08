#!/bin/sh
set -eu

python_error() {
    echo "Python 3.9+ required. Set AGY_DUO_PYTHON=/absolute/path/to/python3 (executable file, no arguments)." >&2
    exit 1
}

if [ "${AGY_DUO_PYTHON+x}" = x ]; then
    interpreter=$AGY_DUO_PYTHON
    case "$interpreter" in
        /*) ;;
        *) python_error ;;
    esac
    case "$interpreter" in
        */../*|*/..|*'`'*|*"$(printf '\r')"*|*'
'*) python_error ;;
    esac
    [ -f "$interpreter" ] && [ -x "$interpreter" ] || python_error
else
    interpreter=$(command -v python3) || python_error
fi

exec "$interpreter" -I -B "$(dirname "$0")/scripts/install.py" "$@"
