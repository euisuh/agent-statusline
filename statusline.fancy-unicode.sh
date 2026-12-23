#!/bin/bash
STATUSLINE_THEME="${STATUSLINE_THEME:-unicode}" exec /bin/bash "$(dirname -- "${BASH_SOURCE[0]}")/statusline-render.sh" "$@"
