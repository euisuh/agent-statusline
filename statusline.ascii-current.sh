#!/bin/bash
STATUSLINE_THEME="${STATUSLINE_THEME:-ascii}" exec /bin/bash "$(dirname -- "${BASH_SOURCE[0]}")/statusline-render.sh" "$@"
