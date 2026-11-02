#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")/.."
mkdir -p .local/obs
audio_mode="$(.venv/bin/python tools/stream_audio.py mode)"
if [[ "$audio_mode" == quiet ]]; then
    .venv/bin/python tools/stream_audio.py enable
fi
printf '%s' "$$" > .local/obs/obs.pid
export QT_QPA_PLATFORM=xcb
exec flatpak run --socket=x11 --nosocket=wayland --env=FONTCONFIG_FILE="$PWD/configs/obs-fonts.conf" com.obsproject.Studio --profile DFYLocal --collection DFYLocal --disable-missing-files-check
