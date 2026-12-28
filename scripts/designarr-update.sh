#!/usr/bin/env sh
# Puts a released version of Designarr (the shared design system) in app/static/vendor/designarr.
# Usage: scripts/designarr-update.sh v0.1.3   (needs `gh` logged in: the Designarr repo is private)
# Afterwards: check the pages in light, dark and at 390 px, and remove anything from app.css that Designarr now covers.
set -eu
v=${1:?usage: scripts/designarr-update.sh vX.Y.Z}
cd "$(dirname "$0")/.."
dir=app/static/vendor/designarr
mkdir -p "$dir"
get() { gh api "repos/svdtoorren/designarr/contents/$1?ref=$v" -H "Accept: application/vnd.github.raw" > "$dir/$2.tmp" && mv "$dir/$2.tmp" "$dir/$2"; }
get dist/designarr.css designarr.css
get dist/designarr-media.css designarr-media.css
get dist/designarr-calendar.css designarr-calendar.css
get dist/designarr.js designarr.js
get dist/designarr-calendar.js designarr-calendar.js
get NOTICE NOTICE
echo "${v#v}" > "$dir/VERSION"
# new ?v= so browsers fetch the new files
sed -i -E "s#(vendor/designarr/designarr(-media|-calendar)?\.css\?v=)[0-9.]+#\1${v#v}#g" app/static/index.html
echo "Designarr ${v#v} in $dir"
