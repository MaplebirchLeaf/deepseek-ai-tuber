#!/usr/bin/env bash
set -euo pipefail
repo_root="$(cd -- "$(dirname -- "$0")/.." && pwd)"
cargo_bin="$(command -v -- "${CARGO_BIN:-cargo}" || true)"
if [[ ! -f "$cargo_bin" || ! -x "$cargo_bin" ]]; then
    echo '未找到现有 Cargo，请先准备 Rust 工具链；此脚本不安装依赖。' >&2
    exit 1
fi
export CARGO_BUILD_JOBS="${CARGO_BUILD_JOBS:-2}"
export CARGO_TARGET_DIR="$repo_root/rust/broadcaster-core/target"
"$cargo_bin" build --offline --locked --release \
    --manifest-path "$repo_root/rust/broadcaster-core/Cargo.toml" \
    --bin deepseek-broadcaster
printf '已构建 Rust 主播核心：%s\n' "$CARGO_TARGET_DIR/release/deepseek-broadcaster"
