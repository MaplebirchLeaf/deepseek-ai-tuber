#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")/.."
mkdir -p .local/obs
audio_mode="$(.venv/bin/python tools/stream_audio.py mode)"
if [[ "$audio_mode" == quiet ]]; then
    .venv/bin/python tools/stream_audio.py enable
fi
printf '%s' "$$" > .local/obs/obs.pid

# Optional per-user font isolation; never changes system fonts or starts output.
font_config="${DAFEIYU_OBS_FONTCONFIG:-$HOME/.config/deepseek-ai-tuber/obs-fonts/fontconfig.conf}"
if [[ ! -f "$font_config" ]]; then
    font_config="$PWD/configs/obs-fonts.conf"
fi
export QT_QPA_PLATFORM=xcb
exec flatpak run --socket=x11 --nosocket=wayland --filesystem="$(dirname -- "$font_config"):ro" \
    --env=FONTCONFIG_FILE="$font_config" com.obsproject.Studio --profile '伴侣本地采集' \
    --collection DFYLocal --disable-missing-files-check
