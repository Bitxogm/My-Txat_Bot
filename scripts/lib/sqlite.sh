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

_lexical_copies() {  # <data/rag> <destino> [fichero...]
  local from="$1" to="$2" name
  shift 2
  for name in "$@"; do
    sqlite_backup "$from/$name" "$to/$name" && chmod 600 "$to/$name" || return 1
  done
}

# rag_index_archive CARPETA_DATA DESTINO.tar.gz: empaqueta el índice del RAG (data/rag/chroma) si
# existe, con los índices léxicos (data/rag/lexical.sqlite3 y lexical-local.sqlite3, ADR-028 y
# ADR-029) si los hay. Los SQLite se copian con .backup, no en caliente; los ficheros HNSW sí van en caliente, así que una copia hecha con el
# backend escribiendo puede salir incompleta: rag-index la rehace (docs/specs/rag.md, "Copias de
# seguridad"). Devuelve 1 si algo falla (o si alguno es un enlace simbólico), sin abortar.
rag_index_archive() {
  local index="$1/rag/chroma" out="$2" tmp name lexical
  local -a members=(chroma)
  # The backend can write in data/rag: a symlinked index (or its SQLite) is never followed.
  [[ -L "$index" || -L "$index/chroma.sqlite3" ]] && return 1
  for name in lexical.sqlite3 lexical-local.sqlite3; do
    lexical="$1/rag/$name"
    [[ -L "$lexical" || -L "$lexical-journal" ]] && return 1
    [[ ! -f "$lexical" ]] || members+=("$name")
  done
  [[ -d "$index" ]] || return 0
  tmp="$(mktemp -d)" || return 1
  if cp -R -- "$index" "$tmp/chroma" \
    && rm -f -- "$tmp/chroma/chroma.sqlite3" "$tmp/chroma/chroma.sqlite3-wal" \
      "$tmp/chroma/chroma.sqlite3-shm" \
    && { [[ ! -f "$index/chroma.sqlite3" ]] \
      || sqlite_backup "$index/chroma.sqlite3" "$tmp/chroma/chroma.sqlite3"; } \
    && _lexical_copies "$1/rag" "$tmp" "${members[@]:1}" \
    && tar -C "$tmp" -czf "$out" "${members[@]}"; then
    rm -rf -- "$tmp"
    return 0
  fi
  rm -rf -- "$tmp" "$out"
  return 1
}
