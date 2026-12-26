# shellcheck shell=bash
# Escritura segura en data/rag/sources, común a los scripts que dejan allí las fuentes del RAG
# (docs/specs/rag-sources.md, "Escritura segura"). Se carga con source; espera REPO definido.
#
# El contenedor del backend corre con este mismo uid y escribe en data/: en cualquier carpeta de
# allí podría plantar un enlace (que una redirección seguiría) o un hook de git (que se ejecutaría
# en este host), aunque sea privada y recién creada. Por eso cada fuente se genera FUERA de data/,
# en una carpeta temporal del repo que el contenedor no ve, y se mueve de una vez al final.
#
# Variables opcionales:
#   TXAT_RAG_SOURCES_DIR  carpeta de las fuentes (def. <repo>/data/rag/sources)
#   TXAT_RAG_STAGING_DIR  dónde se crea la temporal (def. <repo>): fuera de data/ y en su mismo disco

umask 077

die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

# rag_begin <fuente>: deja en NEW la carpeta donde escribir y entra en la de las fuentes, para que
# rag_commit trabaje sobre ella aunque alguien cambie la ruta después.
rag_begin() {
  local base rest part staging data given
  NAME="$1"
  STAGE=""
  [[ "$(id -u)" -ne 0 ]] || die "no lo ejecutes como root: el backend no podría leer la fuente"

  # The work goes on from inside the sources folder: a relative PATH entry would run what is there.
  while IFS= read -r -d : part; do
    [[ "$part" == /* ]] || die "PATH tiene una entrada vacía o relativa ('$part'): quítala"
  done <<<"$PATH:"

  staging="$(realpath -e -- "${TXAT_RAG_STAGING_DIR:-$REPO}")" || die "no existe TXAT_RAG_STAGING_DIR"

  # base is out of the container's reach (data/ itself is its mount point); what hangs from it
  # is not, so no part of it may be a link.
  mkdir -p -- "$REPO/data"
  data="$(realpath -e -- "$REPO/data")"
  given="$(realpath -ms -- "${TXAT_RAG_SOURCES_DIR:-$REPO/data/rag/sources}")"
  if [[ "$given" == "$REPO/data/"* ]]; then
    base="$data"
    rest="${given#"$REPO/data/"}"
  elif [[ "$given" == "$data/"* ]]; then
    base="$data"
    rest="${given#"$data/"}"
  else
    base="$(realpath -e -- "$(dirname -- "$given")")" \
      || die "no existe la carpeta que contiene $given"
    rest="$(basename -- "$given")"
  fi
  SOURCES="$base"
  while IFS= read -r -d / part; do
    SOURCES="$SOURCES/$part"
    [[ ! -L "$SOURCES" ]] || die "$SOURCES es un enlace simbólico: no se toca"
    [[ -d "$SOURCES" ]] || mkdir -- "$SOURCES"
  done <<<"$rest/"
  cd -P -- "$SOURCES"
  # The builtin pwd re-resolves the string it keeps; the external one asks the kernel.
  [[ "$(/bin/pwd -P)" == "$SOURCES" ]] || die "$SOURCES ha cambiado mientras se comprobaba"
  [[ -O . ]] || die "$SOURCES es de otro usuario: ejecútalo con el dueño de data/"
  [[ ! -L "./$NAME" ]] || die "$SOURCES/$NAME es un enlace simbólico: no se toca"

  [[ "$staging/" != "$base/"* && "$staging/" != "$data/"* ]] \
    || die "la carpeta temporal debe estar fuera de $base y de $data"
  # On another disk mv would copy file by file inside data/, and the race would be back.
  [[ "$(stat -c %d -- "$staging")" == "$(stat -c %d .)" ]] \
    || die "$staging y $SOURCES están en discos distintos: usa TXAT_RAG_STAGING_DIR"
  for part in "$staging"/.rag-staging.*; do
    [[ ! -d "$part" ]] || printf 'AVISO: quedan restos de una ejecución interrumpida en %s\n' "$part" >&2
  done
  trap rag_cleanup EXIT
  STAGE="$(mktemp -d "$staging/.rag-staging.XXXXXX")"
  NEW="$STAGE/new"
  mkdir -- "$NEW" "$STAGE/old"
}

# If the new copy didn't make it, the previous one goes back; if it can't, it is kept.
rag_cleanup() {
  [[ -n "$STAGE" && -d "$STAGE" ]] || return 0
  if [[ -d "$NEW" && -e "$STAGE/old/$NAME" ]]; then
    if [[ -e "./$NAME" || -L "./$NAME" ]] || ! mv -T -- "$STAGE/old/$NAME" "./$NAME"; then
      printf 'AVISO: la copia anterior está en %s\n' "$STAGE/old/$NAME" >&2
      return 0
    fi
  fi
  chmod -R u+rwX -- "$STAGE"
  rm -rf -- "$STAGE"
}

# rag_commit: NEW pasa a ser la fuente.
rag_commit() {
  if [[ -e "./$NAME" || -L "./$NAME" ]]; then
    mv -T -- "./$NAME" "$STAGE/old/$NAME"
  fi
  mv -T -- "$NEW" "./$NAME"
}
