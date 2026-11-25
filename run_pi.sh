#!/usr/bin/env bash
# Run the Smart Retail Shelf Monitor on a Raspberry Pi (64-bit Raspberry Pi OS, Pi 4 / Pi 5).
#
# First run installs everything (takes a while); later runs start straight away.
#   ./run_pi.sh                   # auto: ribbon camera module if connected, otherwise USB webcam 0
#   ./run_pi.sh picam             # force the ribbon camera module
#   ./run_pi.sh 0                 # force a USB webcam (index 0, 1, ...)
#   ./run_pi.sh picam --threshold 5   # extra options are passed through to the app
set -euo pipefail
cd "$(dirname "$0")"

if [ "$(uname -m)" != "aarch64" ]; then
    echo "Warning: this is not 64-bit ARM. PyTorch needs 64-bit Raspberry Pi OS (Pi 4 / Pi 5)." >&2
fi

VENV=".venv-pi"
if [ ! -x "$VENV/bin/python" ]; then
    echo ">> First-time setup: installing system packages (needs sudo)..."
    sudo apt-get update
    sudo apt-get install -y python3-venv python3-tk v4l-utils libgl1
    sudo apt-get install -y rpicam-apps || sudo apt-get install -y libcamera-apps

    echo ">> Creating virtual environment in $VENV ..."
    python3 -m venv "$VENV"
    "$VENV/bin/python" -m pip install --upgrade pip

    echo ">> Installing CPU-only PyTorch (no GPU on the Pi)..."
    "$VENV/bin/python" -m pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu

    echo ">> Installing the rest of the requirements..."
    "$VENV/bin/python" -m pip install -r requirements.txt
    sha256sum requirements.txt > "$VENV/.requirements.sha256"
fi

# After a git pull, install any new requirement (for example Flask for the admin portal).
if ! sha256sum --status -c "$VENV/.requirements.sha256" 2>/dev/null; then
    echo ">> requirements.txt changed: updating Python packages..."
    "$VENV/bin/python" -m pip install -r requirements.txt
    sha256sum requirements.txt > "$VENV/.requirements.sha256"
fi

CAM_LIST_TOOL="$(command -v rpicam-hello || command -v libcamera-hello || true)"
has_picam() {
    # rpicam-hello prints the camera list on stderr, so read both streams.
    [ -n "$CAM_LIST_TOOL" ] && "$CAM_LIST_TOOL" --list-cameras 2>&1 | grep -qE '^[[:space:]]*[0-9]+ : '
}

SOURCE="auto"
if [ $# -gt 0 ] && [[ "$1" != --* ]]; then
    SOURCE="$1"
    shift
fi

if [ "$SOURCE" = "auto" ]; then
    if has_picam; then SOURCE="picam"; else SOURCE="0"; fi
fi

if [ "$SOURCE" = "picam" ]; then
    if ! has_picam; then
        echo "No Raspberry Pi camera module detected." >&2
        echo "Check the ribbon cable (power off first!), then test with: rpicam-hello --list-cameras" >&2
        exit 1
    fi
    echo ">> Using the Raspberry Pi camera module"
elif [ ! -e "/dev/video$SOURCE" ]; then
    echo "Camera /dev/video$SOURCE not found. Detected cameras:" >&2
    v4l2-ctl --list-devices 2>/dev/null || ls /dev/video* 2>/dev/null || echo "  (none - is the USB webcam plugged in?)" >&2
    exit 1
else
    echo ">> Using USB webcam /dev/video$SOURCE"
fi

echo ">> Admin portal: http://$(hostname).local:8080  (or http://$(hostname -I | awk '{print $1}'):8080)"

# Smaller inference size + detecting every 3rd frame keeps the Pi responsive.
exec "$VENV/bin/python" shelf_monitor.py \
    --source "$SOURCE" --imgsz 320 --skip 3 "$@"
