#!/usr/bin/env bash
set -euo pipefail
repo_root="$(cd -- "$(dirname -- "$0")/.." && pwd)"
cargo_bin="$(command -v -- "${CARGO_BIN:-cargo}" || true)"
if [[ ! -f "$cargo_bin" || ! -x "$cargo_bin" ]]; then
    echo '未找到现有 Cargo，请先准备 Rust 工具链；此脚本不安装依赖。' >&2
    exit 1
fi
export CARGO_BUILD_JOBS="${CARGO_BUILD_JOBS:-2}"
export CARGO_TARGET_DIR="$repo_root/rust/game-state-reader/target"
"$cargo_bin" build --offline --locked --release \
    --manifest-path "$repo_root/rust/game-state-reader/Cargo.toml" \
    --bin deepseek-game-state
# The checkout may be on fuseblk with synthetic 0777 modes. Keep the executed
# read-only helper on the user's private filesystem with actual permissions.
reader_dir="$HOME/.local/lib/deepseek-ai-tuber/game-state"
install -d -m 700 -- "$reader_dir"
reader_temp="$(mktemp "$reader_dir/.reader.XXXXXX")"
trap 'rm -f -- "$reader_temp"' EXIT
install -m 700 -- "$CARGO_TARGET_DIR/release/deepseek-game-state" "$reader_temp"
mv -f -- "$reader_temp" "$reader_dir/deepseek-game-state"
trap - EXIT
export CARGO_TARGET_DIR="$repo_root/rust/broadcaster-core/target"
"$cargo_bin" build --offline --locked --release \
    --manifest-path "$repo_root/rust/broadcaster-core/Cargo.toml" \
    --bin deepseek-broadcaster
printf '已构建 Rust 主播核心：%s\n' "$CARGO_TARGET_DIR/release/deepseek-broadcaster"
