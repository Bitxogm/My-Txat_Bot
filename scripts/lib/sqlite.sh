# shellcheck shell=bash
# Funciones de SQLite compartidas por scripts/update.sh y scripts/backup.sh (se cargan con source).
# Usan sqlite3 si está instalado y, si no, el módulo sqlite3 de python3.

# sqlite_backup ORIGEN DESTINO: copia consistente en caliente (API .backup de SQLite, segura con WAL).
sqlite_backup() {
  if command -v sqlite3 >/dev/null; then
    sqlite3 "$1" ".backup '$2'"
  else
    python3 -I -c 'import sqlite3, sys
src, dst = sqlite3.connect(sys.argv[1]), sqlite3.connect(sys.argv[2])
src.backup(dst); dst.close(); src.close()' "$1" "$2"
  fi
}

# sqlite_check FICHERO: imprime el resultado de PRAGMA integrity_check ("ok" si está sana).
sqlite_check() {
  if command -v sqlite3 >/dev/null; then
    sqlite3 "$1" "PRAGMA integrity_check;"
  else
    python3 -I -c 'import sqlite3, sys
print(sqlite3.connect(sys.argv[1]).execute("PRAGMA integrity_check").fetchone()[0])' "$1"
  fi
}

# rag_index_archive CARPETA_DATA DESTINO.tar.gz: empaqueta el índice del RAG (data/rag/chroma) si
# existe, con los índices léxicos (data/rag/lexical.sqlite3 y lexical-local.sqlite3, ADR-028 y
# ADR-029) si los hay. Copia rag_index_copy.py, que no sigue enlaces aunque el backend los cambie
# a mitad, y por eso necesita python3. Devuelve 1 si algo falla, sin abortar ni dejar el destino.
rag_index_archive() {
  local out="$2" tmp
  local -a members
  tmp="$(mktemp -d)" || return 1
  if ! python3 -I "$(dirname "${BASH_SOURCE[0]}")/rag_index_copy.py" "$1" "$tmp"; then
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
