#!/usr/bin/env bash
# Actualiza la instancia de uso (la Kali del Aorus) a una etiqueta de versión (docs/deploy.md, sección 8).
#
#   scripts/update.sh v0.2.0
#
# 1. Copia de seguridad de data/: la base SQLite con su API de copia en caliente (.backup), los
#    ficheros subidos y el índice del RAG (rag-index.tar.gz), en
#    ~/txat-backups/<fecha>-antes-de-<etiqueta>/. Nunca borra copias.
# 2. git fetch --tags (antes de nada, para comprobar que la etiqueta existe) y checkout.
# 3. docker compose up -d --build (con el perfil de Ollama, como en la guía).
# 4. Espera a que /api/health responda. Si algo falla, se para y explica cómo volver a la versión
#    anterior y restaurar la copia: no deshace nada por su cuenta.
#
# Variables opcionales:
#   TXAT_BACKUP_DIR       carpeta de las copias (def. ~/txat-backups)
#   TXAT_COMPOSE_PROFILE  perfil de Compose (def. "ollama"; vacío si Ollama no va en el Compose)
#   TXAT_HEALTH_TIMEOUT   segundos de espera al healthcheck (def. 180)
set -Eeuo pipefail

TAG="${1:-}"
BACKUP_ROOT="${TXAT_BACKUP_DIR:-$HOME/txat-backups}"
PROFILE="${TXAT_COMPOSE_PROFILE-ollama}"
HEALTH_TIMEOUT="${TXAT_HEALTH_TIMEOUT:-180}"

say() { printf '\n==> %s\n' "$*"; }
die() { printf '\nERROR: %s\n' "$*" >&2; exit 1; }

compose() {
  if [[ -n "$PROFILE" ]]; then docker compose --profile "$PROFILE" "$@"; else docker compose "$@"; fi
}

if [[ ! "$TAG" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  die "uso: scripts/update.sh vX.Y.Z (la instancia de uso solo se actualiza a etiquetas)"
fi

# The repo is wherever this script lives: no fixed path like ~/My-Txat_Bot.
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
cd "$REPO"
git rev-parse --is-inside-work-tree >/dev/null 2>&1 || die "$REPO no es un repositorio git"
# shellcheck source=SCRIPTDIR/lib/sqlite.sh
source "$REPO/scripts/lib/sqlite.sh"

for cmd in git docker curl tar; do
  command -v "$cmd" >/dev/null || die "falta '$cmd'"
done
command -v sqlite3 >/dev/null || command -v python3 >/dev/null \
  || die "falta sqlite3 (o python3) para copiar la base de datos"

# Local changes to tracked files would block the checkout or be mixed into the new version.
if [[ -n "$(git status --porcelain --untracked-files=no)" ]]; then
  die "hay cambios locales en ficheros del repositorio (git status): guárdalos o descártalos antes"
fi

PREVIOUS="$(git describe --tags --exact-match 2>/dev/null || git rev-parse --short HEAD)"
BACKEND_PORT=""
if [[ -f .env ]]; then
  BACKEND_PORT="$(sed -n 's/^BACKEND_PORT=\([0-9]\{1,5\}\)$/\1/p' .env | tail -n 1)"
fi
HEALTH_URL="http://127.0.0.1:${BACKEND_PORT:-8000}/api/health"
DB="data/txatbot.db"
DEST="$BACKUP_ROOT/$(date +%Y-%m-%d-%H%M%S)-antes-de-$TAG"

how_to_go_back() {
  cat >&2 <<HELP

La actualización a $TAG no ha terminado bien. No se ha deshecho nada automáticamente.
Para volver a la versión anterior ($PREVIOUS), desde $REPO:

  1. Parar el backend:
       docker compose ${PROFILE:+--profile $PROFILE }stop backend
  2. Volver a la versión anterior:
       git checkout $PREVIOUS
HELP
  if [[ -f "$DEST/txatbot.db" ]]; then
    cat >&2 <<HELP
  3. Restaurar la base de datos (la nueva versión puede haberla migrado y la anterior no la entiende):
       cp "$DEST/txatbot.db" $DB && rm -f $DB-wal $DB-shm
HELP
  fi
  if [[ -f "$DEST/uploads.tar.gz" ]]; then
    cat >&2 <<HELP
  4. Restaurar los ficheros subidos:
       rm -rf data/uploads && tar -C data -xzf "$DEST/uploads.tar.gz"
HELP
  fi
  if [[ -f "$DEST/rag-index.tar.gz" ]]; then
    cat >&2 <<HELP
  4b. Restaurar el índice del RAG (con el backend parado):
       rm -rf data/rag/chroma data/rag/lexical.sqlite3 data/rag/lexical.sqlite3-journal data/rag/lexical-local.sqlite3 data/rag/lexical-local.sqlite3-journal && tar -C data/rag -xzf "$DEST/rag-index.tar.gz"
HELP
  fi
  cat >&2 <<HELP
  5. Volver a levantar:
       docker compose ${PROFILE:+--profile $PROFILE }up -d --build

La copia de seguridad se queda en $DEST (este script nunca borra copias).
Para ver qué ha fallado: docker compose logs --tail 50 backend
HELP
}

say "Versión actual: $PREVIOUS -> $TAG"
git fetch --tags --quiet origin
git rev-parse --quiet --verify "refs/tags/$TAG^{commit}" >/dev/null \
  || die "la etiqueta $TAG no existe en origin (git tag -l): no se ha cambiado nada"

say "1/4 Copia de seguridad de data/ en $DEST"
# La copia lleva el hash de la contraseña y, si se generó, el secreto de sesión (ADR-026): solo
# la lee el dueño (carpetas 700, ficheros 600). Solo durante la copia: con umask 077 el checkout
# dejaría ficheros 600 que los usuarios no root de los contenedores no podrían leer.
PREVIOUS_UMASK="$(umask)"
umask 077
mkdir -p "$DEST"
echo "$PREVIOUS" > "$DEST/version-anterior.txt"
if [[ -f "$DB" ]]; then
  sqlite_backup "$DB" "$DEST/txatbot.db"
  [[ "$(sqlite_check "$DEST/txatbot.db")" == "ok" ]] || die "la copia de la base no pasa integrity_check"
else
  echo "No hay $DB todavía (instalación nueva): nada que copiar de la base."
fi
if [[ -d data/uploads ]]; then
  tar -C data -czf "$DEST/uploads.tar.gz" uploads
fi
rag_index_archive data "$DEST/rag-index.tar.gz" \
  || echo "Aviso: no se ha podido copiar el índice del RAG (rag-index lo rehace)."
umask "$PREVIOUS_UMASK"
ls -l "$DEST"

say "2/4 Pasar a $TAG"

# From here on, any failure leaves a half-updated install: explain how to go back.
trap 'how_to_go_back' ERR
git -c advice.detachedHead=false checkout --quiet "$TAG"

say "3/4 Reconstruir y levantar los contenedores"
compose up -d --build

say "4/4 Esperar a $HEALTH_URL (hasta ${HEALTH_TIMEOUT} s)"
deadline=$((SECONDS + HEALTH_TIMEOUT))
until curl -fsS --max-time 5 "$HEALTH_URL" 2>/dev/null | grep -q '"status":"ok"'; do
  if ((SECONDS >= deadline)); then
    echo "El backend no responde en $HEALTH_URL tras ${HEALTH_TIMEOUT} s." >&2
    false # triggers how_to_go_back
  fi
  sleep 3
done
trap - ERR

say "Actualizado a $TAG. Copia previa en $DEST"
curl -fsS "$HEALTH_URL"
echo
