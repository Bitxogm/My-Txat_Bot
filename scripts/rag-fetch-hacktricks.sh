#!/usr/bin/env bash
# Clona HackTricks (solo el markdown) en data/rag/sources/hacktricks, fijado a un commit, siempre
# de cero (docs/specs/rag.md, ADR-027). Se ejecuta en el host: la imagen del
# backend no lleva git y el contenedor no sale a internet. Después: app.cli rag-index o rag-update.
#
#   scripts/rag-fetch-hacktricks.sh
#
# El repo entero ocupa ~1,3 GB por las imágenes: clon parcial (--filter=blob:none, profundidad 1)
# con sparse-checkout de src/**/*.md, ~30 MB. Licencia CC BY-NC 4.0: el contenido no entra nunca
# en este repo (data/ está fuera de git) y cada cita enlaza a la página original.
#
# Para subir de versión: cambiar COMMIT en una PR, ejecutar esto y después rag-update.
#
# Variables opcionales:
#   TXAT_RAG_SOURCES_DIR  carpeta de las fuentes (def. <repo>/data/rag/sources, como RAG_SOURCES_DIR)
set -Eeuo pipefail

COMMIT="15530bc0a5bfe23279eccaef373b14c6b0961cdd"
URL="https://github.com/HackTricks-wiki/hacktricks.git"

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
SOURCES="${TXAT_RAG_SOURCES_DIR:-$REPO/data/rag/sources}"
DEST="$SOURCES/hacktricks"

die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
command -v git >/dev/null || die "falta git"

# The backend can write to data/: never run git on anything already there (a planted
# .git/config with core.fsmonitor, hooksPath or a smudge filter would run on this host).
# Always a fresh clone in a private temporary folder, swapped in at the end.
mkdir -p "$SOURCES"
[[ -L "$SOURCES" || -L "$DEST" ]] && die "$SOURCES o $DEST es un enlace simbólico: no se toca"
# mktemp -d already creates it 0700 (only this user) until it is complete.
NEW="$(mktemp -d "$SOURCES/.hacktricks-new.XXXXXX")"
OLD=""
cleanup() { rm -rf -- "$NEW" ${OLD:+"$OLD"}; }
trap cleanup EXIT

git -C "$NEW" init --quiet
git -C "$NEW" remote add origin "$URL"
# A symlink in the repo is checked out as a plain text file holding its target, never as a link
# (the backend refuses links anyway: adapters/rag/files.py).
git -C "$NEW" config core.symlinks false
git -C "$NEW" sparse-checkout set --no-cone '/src/**/*.md'

echo "==> Bajando HackTricks en el commit ${COMMIT:0:12} (solo markdown)"
git -C "$NEW" fetch --quiet --depth 1 --filter=blob:none origin "$COMMIT"
git -C "$NEW" -c advice.detachedHead=false checkout --quiet --detach "$COMMIT"
[[ "$(git -C "$NEW" rev-parse HEAD)" == "$COMMIT" ]] || die "el clon no quedó en $COMMIT"
chmod 755 "$NEW"  # the backend container reads it with another uid

if [[ -e "$DEST" ]]; then
  OLD="$(mktemp -d "$SOURCES/.hacktricks-old.XXXXXX")"
  mv -- "$DEST" "$OLD/"
fi
mv -- "$NEW" "$DEST"
NEW=""

files="$(find "$DEST/src" -type f -name '*.md' | wc -l)"
size="$(du -sh "$DEST" | cut -f1)"
echo "==> Listo: $files ficheros markdown, $size en $DEST"
echo "    Siguiente paso: app.cli rag-index (la primera vez) o rag-update"
