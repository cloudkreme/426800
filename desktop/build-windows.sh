#!/usr/bin/env bash
set -euo pipefail

repo=$(cd "$(dirname "$0")/.." && pwd)
build=$(mkdir -p "${1:?Usage: desktop/build-windows.sh PATH_TO_BUILD_DIRECTORY}" && cd "$1" && pwd)
cache="$build/cache"
stage="$build/stage"
version=$(node -p 'require(process.argv[1]).version' "$repo/desktop/package.json")
installer="$build/426800-Setup-$version-x64.exe"
mkdir -p "$cache"

download() {
  local url=$1 file=$2 sum=$3
  if ! printf '%s  %s\n' "$sum" "$file" | sha256sum --check --status; then
    curl -fLsS --retry 2 --output "$file.part" "$url"
    printf '%s  %s\n' "$sum" "$file.part" | sha256sum --check
    mv "$file.part" "$file"
  fi
}

download 'https://github.com/electron/electron/releases/download/v45.7.0/electron-v45.7.0-win32-x64.zip' "$cache/electron-win.zip" '911cf1d9f6f0af55971f53a3e316b5c22706eaba6c54095f976446932c3cfd82'
download 'https://github.com/astral-sh/python-build-standalone/releases/download/20261208/cpython-3.12.16%2B20261208-x86_64-pc-windows-msvc-install_only.tar.gz' "$cache/python.tar.gz" 'a5cba4b190026e24b39c7c86393158f3efb13650ae082620470fdc8cdab7bd74'
download 'https://cdn.jsdelivr.net/npm/@supabase/supabase-js@2.118.0/dist/umd/supabase.js' "$cache/supabase.js" 'ee3be8de192b97cb1d73d1e95d6b82bb1f6b658c0f97c4ef757fc331996ed3d3'

# Use a fresh staging directory so deleted modules cannot leak into a release.
rm -rf "$stage"
mkdir -p "$stage"
unzip -q "$cache/electron-win.zip" -d "$stage"
mv "$stage/electron.exe" "$stage/426800.exe"
mkdir -p "$build/icon-tool"
cp "$repo/desktop/"{package.json,package-lock.json,brand.cjs} "$build/icon-tool/"
npm ci --prefix "$build/icon-tool" --ignore-scripts --no-audit --no-fund
node "$build/icon-tool/brand.cjs" "$stage/426800.exe" "$repo/desktop/426800.ico"
app_dir="$stage/resources/app"
bridge_dir="$stage/resources/bridge"
python_dir="$stage/resources/python"
mkdir -p "$app_dir/site" "$bridge_dir/models"
cp "$repo/desktop/"{launch.cjs,main.cjs,update.cjs,package.json,release-notes.json,426800.ico} "$app_dir/"
cp -R "$repo/site/"{index.html,config.js,css,js,favicon-42.svg,discord_cek_kata.user.js} "$app_dir/site/"
mkdir -p "$app_dir/site/api"
mkdir -p "$app_dir/site/api/_bundle"
cp "$repo/site/api/_bundle/"{app.html,app.js} "$app_dir/site/api/_bundle/"
cp "$cache/supabase.js" "$app_dir/site/js/supabase.js"
cp "$repo/bridge/"{bridge.py,site_url.txt} "$bridge_dir/"

tar --extract --gzip --file "$cache/python.tar.gz" --directory "$stage/resources" --exclude='*.pdb'
python -m pip --disable-pip-version-check download --dest "$cache/wheels" \
  --platform win_amd64 --implementation cp --python-version 3.12 --abi cp312 \
  --only-binary=:all: --no-deps --require-hashes \
  --index-url https://pypi.org/simple --extra-index-url https://download.pytorch.org/whl/cpu \
  -r "$repo/desktop/requirements-windows.lock"
python -m pip --disable-pip-version-check install --no-index --find-links "$cache/wheels" \
  --target "$python_dir/Lib/site-packages" --platform win_amd64 --implementation cp \
  --python-version 3.12 --abi cp312 --only-binary=:all: --no-deps --no-compile --require-hashes \
  -r "$repo/desktop/requirements-windows.lock"
mv "$python_dir"/Lib/site-packages/*.dll "$python_dir/"
rm -rf "$python_dir/Lib/site-packages/torch/include" "$python_dir/Lib/test" "$python_dir/Lib/site-packages/bin" "$python_dir/Lib/site-packages/Scripts"
find "$python_dir" -name '__pycache__' -type d -prune -exec rm -rf {} +

download 'https://github.com/JaidedAI/EasyOCR/releases/download/pre-v1.1.6/craft_mlt_25k.zip' "$cache/craft.zip" '8dc6a1c703a89ed56308ef742d26ebd45c656248cbbbda6e7fe60e569f873e65'
download 'https://github.com/JaidedAI/EasyOCR/releases/download/v1.3/english_g2.zip' "$cache/english.zip" '1b5eaebf1c062de6205560c97ffcfa8dc0e6f413c340e8adc5cfc57e159f61ff'
unzip -pq "$cache/craft.zip" craft_mlt_25k.pth > "$bridge_dir/models/craft_mlt_25k.pth"
unzip -pq "$cache/english.zip" english_g2.pth > "$bridge_dir/models/english_g2.pth"

"${MAKENSIS:-makensis}" -V2 "-DSTAGE=$stage" "-DINSTALLER=$installer" "-DVERSION=$version" "-DICON=$repo/desktop/426800.ico" "$repo/desktop/installer.nsi"
(cd "$build" && sha256sum "$(basename "$installer")" > "$(basename "$installer").sha256")
printf '%s\n' "$installer"
