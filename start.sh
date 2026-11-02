#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
export LUNA_CONFIG_PATH="${LUNA_CONFIG_PATH:-$HOME/.config/deepseek-ai-tuber/config.json}"
export LUNA_LINUX_LIPSYNC=1
if [[ ! -x .venv/bin/python ]]; then
    echo '缺少本项目 .venv/bin/python，请先按 README.md 准备现有 Python 环境。' >&2
    exit 1
fi
if [[ ! -f "$LUNA_CONFIG_PATH" ]]; then
    echo '尚未准备本机配置，请按 README.md 运行 tools/prepare_api_test.py。' >&2
    exit 1
fi
if [[ ! -x .local/bin/dafeiyu-control ]]; then
    echo '尚未构建 Go 主控，请运行：bash tools/build_control.sh' >&2
    echo '需要回到原 NiceGUI 后台时运行：bash start_legacy.sh' >&2
    exit 1
fi
audio_mode="$(.venv/bin/python tools/stream_audio.py mode)"
if [[ "$audio_mode" == quiet ]]; then
    .venv/bin/python tools/stream_audio.py enable
    export PULSE_SINK=dafeiyu_stream
elif [[ "${PULSE_SINK:-}" == dafeiyu_stream ]]; then
    unset PULSE_SINK
fi
exec .local/bin/dafeiyu-control --root "$PWD" --config "$LUNA_CONFIG_PATH" \
    --python "$PWD/.venv/bin/python" "$@"
