#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
test -f README.md -a ! -L README.md
source_url=$(git remote get-url origin)
source_url=${source_url%.git}
[[ "$source_url" =~ ^https://github\.com/mateopinto56-go/[A-Za-z0-9._-]+$ ]] || { echo 'Se requiere origen https://github.com/mateopinto56-go/<repo>'; exit 1; }
[[ -z "${GITHUB_REPOSITORY:-}" || "$GITHUB_REPOSITORY" == "${source_url#https://github.com/}" ]] || { echo 'El origen no es el repositorio del workflow'; exit 1; }
[[ "${source_url##*/}" == "$(basename "$PWD")" ]] || { echo 'El origen no corresponde a esta carpeta'; exit 1; }
export PAGES_SOURCE_URL="$source_url"
test ! -e _site || { echo '_site ya existe; retirarlo antes de construir'; exit 1; }
mkdir _site
pandoc README.md --from=gfm-raw_html --to=html5 --standalone \
  --lua-filter=scripts/pages-links.lua --template=scripts/pages.html --metadata pagetitle="$(basename "$PWD")" \
  --output=_site/index.html
test -s _site/index.html
# Controles del resultado: _site solo contiene index.html (archivo normal) y sin etiquetas activas.
test "$(find _site -mindepth 1 | wc -l | tr -d ' ')" = 1
test -f _site/index.html -a ! -L _site/index.html
if grep -Eiq '<(script|iframe|object|embed)|<[a-z][^>]* on[a-z]+=' _site/index.html; then echo 'HTML activo en la salida'; exit 1; fi
grep -q '<main>' _site/index.html
