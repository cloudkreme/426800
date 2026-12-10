#!/usr/bin/env bash
set -euo pipefail

# Use a Windows build stage created with the same Electron, Python and OCR dependencies as the base.
repo=$(cd "$(dirname "$0")/.." && pwd)
base=${1:?Usage: desktop/build-patch.sh BASE_VERSION FULL_STAGE OUTPUT_DIRECTORY}
stage=$(cd "${2:?Missing full build stage}" && pwd)
out=$(mkdir -p "${3:?Missing output directory}" && cd "$3" && pwd)
version=$(node -p 'require(process.argv[1]).version' "$stage/resources/app/package.json")
node -e 'const [target, base, updater] = process.argv.slice(1); if (!require(updater).newer(target, base)) process.exit(1)' \
  "$version" "$base" "$repo/desktop/update.cjs"
patch=$(mktemp -d "$out/patch-stage.XXXXXX")
trap 'rm -r -- "$patch"' EXIT
mkdir -p "$patch/resources/bridge"
cp -R "$stage/resources/app" "$patch/resources/"
cp "$stage/resources/bridge/"{bridge.py,site_url.txt} "$patch/resources/bridge/"
output="$out/426800-Update-$base-to-$version-x64.exe"
"${MAKENSIS:-makensis}" -V2 "-DSTAGE=$patch" "-DINSTALLER=$output" "-DBASE_VERSION=$base" \
  "-DVERSION=$version" "-DICON=$repo/desktop/426800.ico" "$repo/desktop/installer.nsi"
printf '%s\n' "$output"
