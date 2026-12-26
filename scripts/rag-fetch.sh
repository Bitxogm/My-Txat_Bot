#!/usr/bin/env bash
# Baja una fuente pública del RAG a data/rag/sources/<fuente>, fijada a un commit y siempre de cero
# (docs/specs/rag-sources.md, ADR-029). Se ejecuta en el host: la imagen del backend no lleva git y
# el contenedor no sale a internet. Después, con el backend parado: app.cli rag-update (o
# rag-index --source <fuente>).
#
#   scripts/rag-fetch.sh hacktricks|gtfobins|wstg|mastg
#
# Clon parcial (--filter=blob:none, profundidad 1) con sparse-checkout: solo lo que se indexa. El
# contenido no entra nunca en este repo (data/ está fuera de git) y cada cita enlaza al original.
#
# Para subir de versión: cambiar COMMIT en una PR, ejecutar esto y después rag-update.
#
# Variables opcionales (TXAT_RAG_SOURCES_DIR, TXAT_RAG_STAGING_DIR): scripts/lib/rag-sources.sh.
set -Eeuo pipefail

REPO="$(CDPATH="" cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
# shellcheck source=scripts/lib/rag-sources.sh
source "$REPO/scripts/lib/rag-sources.sh"

[[ $# -eq 1 ]] || die "uso: scripts/rag-fetch.sh hacktricks|gtfobins|wstg|mastg"
case "$1" in
  hacktricks)  # CC BY-NC 4.0. ~1,3 GB por las imágenes; el markdown son ~30 MB
    COMMIT="15530bc0a5bfe23279eccaef373b14c6b0961cdd"
    URL="https://github.com/HackTricks-wiki/hacktricks.git"
    PATHS=('/src/**/*.md')
    ;;
  gtfobins)  # GPL-3.0. Un YAML por binario, sin extensión
    COMMIT="acd524623f9c406acedd2754ebd9c2431f3675ad"
    URL="https://github.com/GTFOBins/GTFOBins.github.io.git"
    PATHS=('/_gtfobins/*')
    ;;
  wstg)  # CC BY-SA 4.0. Sin document/README.md, que es solo el índice de enlaces
    COMMIT="976d9a4b973d011710bcfa3cc4a96b14ffb55ed6"
    URL="https://github.com/OWASP/wstg.git"
    PATHS=('/document/*/**/*.md')
    ;;
  mastg)  # CC BY-SA 4.0. Solo pruebas, técnicas y conocimiento; los index.md son navegación
    COMMIT="eecafaded7676668c97a999b657908ffa3a95836"
    URL="https://github.com/OWASP/mastg.git"
    PATHS=('/tests/**/*.md' '/tests-beta/**/*.md' '/techniques/**/*.md' '/knowledge/**/*.md'
      '/tools/**/*.md' '/best-practices/**/*.md' '!index.md')
    ;;
  *) die "fuente desconocida (hacktricks, gtfobins, wstg o mastg)" ;;
esac

command -v git >/dev/null || die "falta git"
# Always a fresh clone and out of data/: git on anything the container can write to (hooks,
# core.fsmonitor, a smudge filter) would run its code on this host.
rag_begin "$1"

git -C "$NEW" init --quiet
git -C "$NEW" remote add origin "$URL"
# A symlink in the repo is checked out as a plain text file holding its target, never as a link
# (the backend refuses links anyway: adapters/rag/files.py).
git -C "$NEW" config core.symlinks false
git -C "$NEW" sparse-checkout set --no-cone "${PATHS[@]}"

echo "==> Bajando $NAME en el commit ${COMMIT:0:12}"
git -C "$NEW" fetch --quiet --depth 1 --filter=blob:none origin "$COMMIT"
git -C "$NEW" -c advice.detachedHead=false checkout --quiet --detach "$COMMIT"
[[ "$(git -C "$NEW" rev-parse HEAD)" == "$COMMIT" ]] || die "el clon no quedó en $COMMIT"

if [[ "$NAME" == mastg ]]; then
  # The site publishes tests-beta/ under tests/: same layout here, so each path is its URL.
  while IFS= read -r -d '' file; do
    target="$NEW/tests/${file#"$NEW/tests-beta/"}"
    [[ ! -e "$target" ]] || die "tests/ y tests-beta/ tienen el mismo fichero: ${file##*/}"
    mkdir -p -- "${target%/*}"
    mv -T -- "$file" "$target"
  done < <(find "$NEW/tests-beta" -type f -print0)
  find "$NEW/tests-beta" -type d -empty -delete
fi

rag_commit

files="$(find "./$NAME" -path "./$NAME/.git" -prune -o -type f -print | wc -l)"
size="$(du -sh "./$NAME" | cut -f1)"
echo "==> Listo: $files ficheros, $size en $SOURCES/$NAME"
echo "    Siguiente paso, con el backend parado: app.cli rag-update"
