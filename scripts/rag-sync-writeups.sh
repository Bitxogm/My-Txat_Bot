#!/usr/bin/env bash
# Copia tus writeups (los .md de una carpeta) a data/rag/sources/writeups, para el RAG
# (docs/specs/rag-sources.md, ADR-029). Se ejecuta en el host. Después, con el backend parado:
# app.cli rag-update. Lo que ya no esté en la carpeta desaparece también de la copia.
#
#   scripts/rag-sync-writeups.sh [--allow-empty] <carpeta>
#
# Con una carpeta sin ningún .md no toca la copia anterior (suele ser una ruta equivocada), salvo con
# --allow-empty: así se quita el último writeup.
#
# No copia ficheros ni carpetas ocultos, enlaces, ficheros especiales ni nada que no sea .md. La
# carpeta es un argumento a propósito: no se guarda en ningún fichero del repo, que es público.
#
# Variables opcionales (TXAT_RAG_SOURCES_DIR, TXAT_RAG_STAGING_DIR): scripts/lib/rag-sources.sh.
set -Eeuo pipefail
export PATH=/usr/bin:/bin

REPO="$(CDPATH="" cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
# shellcheck source=scripts/lib/rag-sources.sh
source "$REPO/scripts/lib/rag-sources.sh"

ALLOW_EMPTY=0
if [[ $# -eq 2 && "$1" == --allow-empty ]]; then
  ALLOW_EMPTY=1
  shift
fi
[[ $# -eq 1 && -n "$1" && "$1" != -* ]] || die "uso: scripts/rag-sync-writeups.sh [--allow-empty] <carpeta>"

# A host:path is only a local name here: it has to exist, and rsync gets the absolute path.
src="$(realpath -e -- "$1" 2>/dev/null)" || die "no existe la carpeta $1"
[[ -d "$src" ]] || die "$1 no es una carpeta"
[[ "$src" != / ]] || die "no se copia / entero: indica la carpeta de los writeups"
home="$(realpath -e -- "${HOME:-/}" 2>/dev/null)" || home=/
[[ "$src" != "$home" ]] || die "no se copia tu carpeta personal entera: indica la de los writeups"
# Neither inside the repo or data/ nor a folder that contains them (it would copy the sources).
for own in "$REPO" "$(realpath -m -- "$REPO/data")" \
  "$(realpath -m -- "${TXAT_RAG_SOURCES_DIR:-$REPO/data/rag/sources}")"; do
  [[ "$src/" != "$own/"* && "$own/" != "$src/"* ]] \
    || die "la carpeta no puede estar dentro del repo ni de data/, ni contenerlos: $src"
done
[[ -x /usr/bin/rsync ]] || die "falta rsync"

rag_begin writeups

# Clean environment: neither RSYNC_* nor the aliases of ~/.popt change what it does.
/usr/bin/env -i PATH=/usr/bin:/bin LC_ALL=C.UTF-8 /usr/bin/rsync \
  -rt -s --no-links --no-devices --no-specials --chmod=Du=rwx,Fu=rw,go= \
  --exclude='.*' --include='*/' --include='*.md' --exclude='*' --prune-empty-dirs \
  -- "$src/" "$NEW/" || die "rsync ha fallado; la copia anterior sigue igual"

count="$(find "$NEW" -type f -name '*.md' | wc -l)"
[[ "$count" -gt 0 || "$ALLOW_EMPTY" -eq 1 ]] \
  || die "no hay ningún .md en $src; la copia anterior sigue igual (--allow-empty para vaciarla)"

rag_commit
echo "==> Listo: $count writeups en $SOURCES/writeups"
big="$(find ./writeups -type f -size +1024k | wc -l)"
[[ "$big" -eq 0 ]] || echo "    AVISO: $big pasan de 1 MB y no se indexarán"
echo "    Siguiente paso, con el backend parado: app.cli rag-update"
