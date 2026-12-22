#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
test -f README.md -a ! -L README.md
source_url=$(git remote get-url origin)
source_url=${source_url%.git}
[[ "$source_url" =~ ^https://github\.com/mateopinto56-go/[A-Za-z0-9._-]+$ ]] || { echo 'The origin must be https://github.com/mateopinto56-go/<repo>'; exit 1; }
[[ -z "${GITHUB_REPOSITORY:-}" || "$GITHUB_REPOSITORY" == "${source_url#https://github.com/}" ]] || { echo 'The origin is not the repository of this workflow'; exit 1; }
[[ "${source_url##*/}" == "$(basename "$PWD")" ]] || { echo 'The origin does not match this folder name'; exit 1; }
export PAGES_SOURCE_URL="$source_url"
test ! -e _site || { echo '_site already exists; remove it before building'; exit 1; }
mkdir _site
pandoc README.md --from=gfm-raw_html --to=html5 --standalone \
  --lua-filter=scripts/pages-links.lua --template=scripts/pages.html --metadata pagetitle="$(basename "$PWD")" \
  --output=_site/index.html
test -s _site/index.html
# Output checks: _site contains only index.html (a regular file), with no active tags.
test "$(find _site -mindepth 1 | wc -l | tr -d ' ')" = 1
test -f _site/index.html -a ! -L _site/index.html
if grep -Eiq '<(script|iframe|object|embed)|<[a-z][^>]* on[a-z]+=' _site/index.html; then echo 'Active HTML in the output'; exit 1; fi
grep -q '<main>' _site/index.html
