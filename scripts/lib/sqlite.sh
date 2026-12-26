# shellcheck shell=bash
# Funciones de SQLite compartidas por scripts/update.sh y scripts/backup.sh (se cargan con source).
# Necesitan python3.

_SAFE_COPY="$(dirname "${BASH_SOURCE[0]}")/safe_copy.py"

# sqlite_backup ORIGEN DESTINO: copia consistente en caliente (API de copia de SQLite, segura con
# WAL). El origen se abre en solo lectura y sin seguir enlaces (safe_copy.py explica por qué).
sqlite_backup() {
  python3 -I "$_SAFE_COPY" database "$1" "$2"
}

# sqlite_check FICHERO: imprime el resultado de PRAGMA integrity_check ("ok" si está sana).
# Nunca con el cliente sqlite3: la comprobación evalúa el esquema de la base, que puede venir de un
# backend comprometido, y el cliente trae edit() y writefile(), que ejecutan programas y escriben
# ficheros (también con -safe).
sqlite_check() {
  python3 -I -c 'import sqlite3, sys
print(sqlite3.connect(sys.argv[1]).execute("PRAGMA integrity_check").fetchone()[0])' "$1"
}

# rag_index_archive CARPETA_DATA DESTINO.tar.gz: empaqueta el índice del RAG (data/rag/chroma) si
# existe, con los índices léxicos (data/rag/lexical.sqlite3 y lexical-local.sqlite3, ADR-028 y
# ADR-029) si los hay. Copia safe_copy.py, que no sigue enlaces aunque el backend los cambie a
# mitad. Devuelve 1 si algo falla, sin abortar ni dejar el destino.
rag_index_archive() {
  local out="$2" tmp
  local -a members
  tmp="$(mktemp -d)" || return 1
  if ! python3 -I "$_SAFE_COPY" index "$1" "$tmp"; then
    rm -rf -- "$tmp"
    return 1
  fi
  members=("$tmp"/*)
  if [[ ! -e "${members[0]}" ]]; then  # todavía no hay índice
    rm -rf -- "$tmp"
    return 0
  fi
  if tar -C "$tmp" -czf "$out" -- "${members[@]##*/}"; then
    rm -rf -- "$tmp"
    return 0
  fi
  rm -rf -- "$tmp" "$out"
  return 1
}
