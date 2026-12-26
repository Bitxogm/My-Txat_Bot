#!/usr/bin/env bash
# Copia diaria de data/ de la instancia de uso (docs/deploy.md, sección 7). Pensado para cron.
#
#   scripts/backup.sh
#
# 1. Copia la base SQLite con su API de copia en caliente (.backup) y comprueba integrity_check.
# 2. Empaqueta los ficheros subidos (data/uploads) y el índice del RAG (data/rag/chroma,
#    lexical.sqlite3 y lexical-local.sqlite3, como rag-index.tar.gz) si existen. Las fuentes no
#    entran: las públicas se recuperan con scripts/rag-fetch.sh y los writeups, de su carpeta.
# 3. Deja todo en <TXAT_BACKUP_DIR>/<AAAA-MM-DD>/ (una copia por día: repetirlo el mismo día la
#    sustituye) y borra las copias diarias más antiguas, conservando las TXAT_BACKUP_KEEP últimas.
#    Las copias de scripts/update.sh (<fecha>-antes-de-<etiqueta>) no se tocan nunca.
#
# Variables opcionales:
#   TXAT_BACKUP_DIR   carpeta de las copias (def. ~/txat-backups)
#   TXAT_BACKUP_KEEP  copias diarias que se conservan (def. 14)
set -Eeuo pipefail

BACKUP_ROOT="${TXAT_BACKUP_DIR:-$HOME/txat-backups}"
KEEP="${TXAT_BACKUP_KEEP:-14}"

die() { printf '%s ERROR: %s\n' "$(date '+%F %T')" "$*" >&2; exit 1; }

[[ "$KEEP" =~ ^[1-9][0-9]*$ ]] || die "TXAT_BACKUP_KEEP debe ser un entero mayor que 0"

# The repo is wherever this script lives: no fixed path like ~/My-Txat_Bot.
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
# shellcheck source=SCRIPTDIR/lib/sqlite.sh
source "$REPO/scripts/lib/sqlite.sh"

command -v sqlite3 >/dev/null || command -v python3 >/dev/null \
  || die "falta sqlite3 (o python3) para copiar la base de datos"

DB="$REPO/data/txatbot.db"
[[ -f "$DB" ]] || die "no existe $DB: ¿es la carpeta del repo de la instancia de uso?"

# The copies hold the password hash and maybe the session secret (ADR-026): owner only. This
# script never writes inside the repo, so a strict umask cannot break the containers here.
umask 077
mkdir -p "$BACKUP_ROOT"

DEST="$BACKUP_ROOT/$(date +%F)"
# Build the copy aside and move it into place only when complete: a half-done copy never counts
# as a daily copy, so the rotation below cannot drop a good one in its favour.
WORK="$(mktemp -d "$BACKUP_ROOT/.en-curso-XXXXXX")"
trap 'rm -rf -- "$WORK"' EXIT

sqlite_backup "$DB" "$WORK/txatbot.db"
check="$(sqlite_check "$WORK/txatbot.db")"
[[ "$check" == "ok" ]] || die "la copia de la base no pasa integrity_check: $check"
if [[ -d "$REPO/data/uploads" ]]; then
  tar -C "$REPO/data" -czf "$WORK/uploads.tar.gz" uploads
fi
# The index can be rebuilt (rag-index): a failed copy is a warning, not a failed backup.
rag_index_archive "$REPO/data" "$WORK/rag-index.tar.gz" \
  || printf '%s AVISO: no se ha podido copiar el índice del RAG (rag-index lo rehace)\n' \
    "$(date '+%F %T')" >&2

if [[ -e "$DEST" ]]; then
  OLD="$(mktemp -d "$BACKUP_ROOT/.sustituida-XXXXXX")"
  mv -- "$DEST" "$OLD/"
  mv -- "$WORK" "$DEST"
  rm -rf -- "$OLD"
else
  mv -- "$WORK" "$DEST"
fi

# Rotation: only plain daily folders (AAAA-MM-DD). The glob sorts by name, i.e. by date.
shopt -s nullglob
daily=("$BACKUP_ROOT"/[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9])
shopt -u nullglob
removed=0
if ((${#daily[@]} > KEEP)); then
  for old in "${daily[@]:0:${#daily[@]}-KEEP}"; do
    rm -rf -- "$old"
    removed=$((removed + 1))
  done
fi

printf '%s OK: copia en %s (%s), %d copias antiguas borradas\n' \
  "$(date '+%F %T')" "$DEST" "$(du -sh "$DEST" | cut -f1)" "$removed"
