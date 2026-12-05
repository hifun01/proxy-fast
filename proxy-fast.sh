#!/bin/bash
set -Eeuo pipefail

script="$(dirname -- "${BASH_SOURCE[0]}")/proxy_fast/bootstrap.sh"
if [[ ! -r $script ]]; then
    printf '%s\n' 'Standalone install: copy proxy_fast/bootstrap.sh and run it with sudo bash.' >&2
    exit 1
fi
exec bash -- "$script" "$@"
