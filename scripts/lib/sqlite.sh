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
