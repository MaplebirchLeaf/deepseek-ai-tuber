#!/usr/bin/env bash
set -euo pipefail
repo_root="$(cd -- "$(dirname -- "$0")/.." && pwd)"

go_bin=''
if [[ -n "${GO_BIN:-}" ]]; then
    go_bin="$(command -v -- "$GO_BIN" || true)"
elif command -v go >/dev/null 2>&1; then
    go_bin="$(command -v go)"
else
    while IFS= read -r candidate; do
        if [[ -f "$candidate" && -x "$candidate" ]]; then
            go_bin="$candidate"
            break
        fi
    done < <(printf '%s\n' "$HOME"/.local/lib/dafeiyu-toolchains/go*/bin/go | sort -Vr)
fi
if [[ ! -f "$go_bin" || ! -x "$go_bin" ]]; then
    echo '未找到可执行的 Go；请提供现有工具链，例如 GO_BIN=/path/to/go bash tools/build_control.sh。' >&2
    echo '脚本不会下载工具链或安装依赖。' >&2
    exit 1
fi
# Resolve relative GO_BIN before changing into the module directory.
go_bin="$(cd -- "$(dirname -- "$go_bin")" && pwd)/$(basename -- "$go_bin")"
export GOTOOLCHAIN=local GOWORK=off GOPROXY=off GOSUMDB=off
"$go_bin" version
mkdir -p -- "$repo_root/.local/bin"
build_dir="$(mktemp -d "$repo_root/.local/bin/.build-control.XXXXXX")"
trap 'rm -rf -- "$build_dir"' EXIT
cd -- "$repo_root/control"
"$go_bin" build -trimpath -o "$build_dir/dafeiyu-control" ./cmd/dafeiyu
mv -f -- "$build_dir/dafeiyu-control" "$repo_root/.local/bin/dafeiyu-control"
printf '已构建 %s\n' "$repo_root/.local/bin/dafeiyu-control"
