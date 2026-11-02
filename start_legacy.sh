#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
export LUNA_CONFIG_PATH="${LUNA_CONFIG_PATH:-$HOME/.config/deepseek-ai-tuber/config.json}"
export LUNA_LINUX_LIPSYNC=1
audio_mode="$(.venv/bin/python tools/stream_audio.py mode)"
if [[ "$audio_mode" == quiet ]]; then
    .venv/bin/python tools/stream_audio.py enable
    export PULSE_SINK=dafeiyu_stream
elif [[ "${PULSE_SINK:-}" == dafeiyu_stream ]]; then
    unset PULSE_SINK
fi
if [[ ! -f "$LUNA_CONFIG_PATH" ]]; then
    echo '尚未准备本机配置，请按 README.md 运行 tools/prepare_api_test.py。' >&2
    exit 1
fi
exec .venv/bin/python webui.py
