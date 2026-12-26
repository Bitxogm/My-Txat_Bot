#!/usr/bin/env bash
# Renderiza a texto las páginas man de una lista fija en data/rag/sources/man, para el RAG
# (docs/specs/rag-sources.md, "Páginas man", ADR-029). Se ejecuta en el host (la Kali): las páginas
# del contenedor no son las del sistema, y el backend nunca ejecuta man. Después, con el backend
# parado: app.cli rag-update.
#
#   scripts/rag-fetch-man.sh [--dry-run]
#
# --dry-run imprime el comando de cada página, sin ejecutar ni escribir nada.
#
# La lista solo se cambia aquí, en una PR: ni argumentos ni variables la amplían. Las páginas que no
# estén instaladas se saltan con un aviso.
#
# Variables opcionales (TXAT_RAG_SOURCES_DIR, TXAT_RAG_STAGING_DIR): scripts/lib/rag-sources.sh.
set -Eeuo pipefail
export PATH=/usr/bin:/bin

PAGES=(
  nmap:1 ncat:1 socat:1 hydra:1 sqlmap:1 john:1 hashcat:1 gobuster:1 ffuf:1 nikto:1 masscan:8
  tcpdump:8 tshark:1 curl:1 wget:1 ssh:1 scp:1 smbclient:1 rpcclient:1 dig:1 whois:1 openssl:1ssl
)

REPO="$(CDPATH="" cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
# shellcheck source=scripts/lib/rag-sources.sh
source "$REPO/scripts/lib/rag-sources.sh"

DRY_RUN=0
if [[ $# -eq 1 && "$1" == --dry-run ]]; then
  DRY_RUN=1
elif [[ $# -ne 0 ]]; then
  die "uso: scripts/rag-fetch-man.sh [--dry-run]"
fi

# Clean environment and absolute paths, no shell in between: MANOPT, MANPATH, MANROFFOPT, GROFF_*,
# LD_PRELOAD… don't count, nor does ~/.manpath (-C /dev/null). No hyphenation nor justification:
# they would split words and flags, and break the exact search.
man_command() {  # <página> <sección>: deja el argv en ARGV
  ARGV=(/usr/bin/env -i PATH=/usr/bin:/bin LC_ALL=C.UTF-8 MANWIDTH=100
    /usr/bin/man -C /dev/null -M /usr/share/man -P /bin/cat --no-hyphenation --no-justification
    -- "$2" "$1")
}

for page in "${PAGES[@]}"; do
  [[ "$page" =~ ^[a-z0-9][a-z0-9._+-]{0,31}:[1-9][a-z]{0,8}$ ]] || die "página no válida: $page"
done

if [[ "$DRY_RUN" -eq 1 ]]; then
  for page in "${PAGES[@]}"; do
    man_command "${page%:*}" "${page#*:}"
    printf '%s\n' "${ARGV[*]}"
  done
  exit 0
fi

[[ -x /usr/bin/man && -x /usr/bin/col ]] || die "faltan man o col (paquetes man-db y bsdextrautils)"
rag_begin man

previous="$(find ./man -maxdepth 1 -type f -name '*.txt' 2>/dev/null | wc -l)" || previous=0
rendered=0
missing=()
for page in "${PAGES[@]}"; do
  tool="${page%:*}"
  man_command "$tool" "${page#*:}"
  if "${ARGV[@]}" 2>/dev/null </dev/null | LC_ALL=C.UTF-8 /usr/bin/col -bx >"$NEW/$tool.txt" \
    && [[ -s "$NEW/$tool.txt" ]]; then
    rendered=$((rendered + 1))
  else
    rm -f -- "$NEW/$tool.txt"
    missing+=("$tool")
  fi
done
[[ "$rendered" -gt 0 ]] || die "no se ha podido renderizar ninguna página; la copia anterior sigue igual"

rag_commit
echo "==> Listo: $rendered páginas man, $(du -sh ./man | cut -f1) en $SOURCES/man"
[[ "$rendered" -ge "$previous" ]] || echo "    AVISO: antes había $previous; faltan páginas que sí estaban"
[[ ${#missing[@]} -eq 0 ]] || echo "    Sin página en este sistema: ${missing[*]}"
echo "    Siguiente paso, con el backend parado: app.cli rag-update"
