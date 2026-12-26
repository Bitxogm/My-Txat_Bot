#!/usr/bin/env bash
# Atajo de scripts/rag-fetch.sh hacktricks, que es donde está el commit fijado.
set -euo pipefail
exec "$(dirname "${BASH_SOURCE[0]}")/rag-fetch.sh" hacktricks "$@"
