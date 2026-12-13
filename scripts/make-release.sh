#!/usr/bin/env bash
# 本地打包（不依赖 GitHub Actions）
#
#   bash scripts/make-release.sh                # 打出 dist/ 下的 .cwplugin 与 .zip
#   bash scripts/make-release.sh --tag          # 顺带打 git tag 并创建 Release
#
# 前提：pip install class-widgets-sdk（提供 cw-plugin-pack）；发 Release 还需要 gh 已登录。
set -euo pipefail

cd "$(dirname "$0")/.."

VERSION="$(python3 -c "import json;print(json.load(open('cwplugin.json', encoding='utf-8'))['version'])")"
PLUGIN_ID="$(python3 -c "import json;print(json.load(open('cwplugin.json', encoding='utf-8'))['id'])")"
OUT="dist"

command -v cw-plugin-pack >/dev/null 2>&1 || {
    echo "缺少 cw-plugin-pack，先跑：pip install class-widgets-sdk" >&2
    exit 1
}

mkdir -p "$OUT"
cw-plugin-pack -o "$OUT/${PLUGIN_ID}-${VERSION}.cwplugin"
cw-plugin-pack -f zip -o "$OUT/${PLUGIN_ID}-${VERSION}.zip"
echo
echo "打包完成："
ls -lh "$OUT"

if [ "${1:-}" = "--tag" ]; then
    command -v gh >/dev/null 2>&1 || { echo "缺少 gh，跳过发 Release" >&2; exit 1; }
    git tag -f "v${VERSION}"
    git push -f origin "v${VERSION}"
    gh release create "v${VERSION}" \
        "$OUT/${PLUGIN_ID}-${VERSION}.cwplugin" \
        "$OUT/${PLUGIN_ID}-${VERSION}.zip" \
        --title "v${VERSION}" \
        --notes "见 CHANGELOG.md 的 ${VERSION} 一节"
fi
