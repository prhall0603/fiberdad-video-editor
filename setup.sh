#!/bin/bash
# One-time setup for The Fiber Dad Video Editor
# Run sudo parts first: bash setup.sh --sudo
# Then run user parts:  bash setup.sh

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

if [ "$1" = "--sudo" ]; then
    echo "=== Fiber Dad Video Editor Setup (sudo steps) ==="

    # Install system packages
    echo "[1/3] Installing FFmpeg and cifs-utils..."
    apt-get update -q && apt-get install -y ffmpeg cifs-utils

    # Save NAS credentials
    echo "[2/3] Writing NAS credentials..."
    CREDS="/etc/.truenascreds"
    read -rp "  TrueNAS SMB username [paul]: " NAS_USER
    NAS_USER="${NAS_USER:-paul}"
    read -rsp "  TrueNAS SMB password: " NAS_PASS
    echo ""
    printf "username=%s\npassword=%s\n" "$NAS_USER" "$NAS_PASS" > "$CREDS"
    chmod 600 "$CREDS"
    echo "  Written: $CREDS"

    # Mount + fstab
    echo "[3/3] Mounting TrueNAS at /mnt/truenas..."
    mkdir -p /mnt/truenas
    if mountpoint -q /mnt/truenas; then
        echo "  Already mounted."
    else
        mount -t cifs //192.168.53.240/storage /mnt/truenas \
            -o credentials="$CREDS",uid=1000,gid=1000,vers=3.0 \
            && echo "  Mounted at /mnt/truenas" \
            || echo "  [WARN] CIFS mount failed — script will use GVFS fallback"
    fi

    if ! grep -q "192.168.53.240/storage" /etc/fstab; then
        echo "//192.168.53.240/storage /mnt/truenas cifs credentials=/etc/.truenascreds,uid=1000,gid=1000,vers=3.0,_netdev,nofail 0 0" >> /etc/fstab
        echo "  Added to /etc/fstab"
    fi

    echo ""
    echo "Sudo steps done. Now run:  bash setup.sh"
    exit 0
fi

# ── User steps (no sudo needed) ───────────────────────────────────────────────
echo "=== Fiber Dad Video Editor Setup ==="

# 1. Python venv
echo "[1/3] Creating Python virtual environment..."
python3 -m venv "$SCRIPT_DIR/venv"
source "$SCRIPT_DIR/venv/bin/activate"
pip install --upgrade pip -q
echo "  venv: $SCRIPT_DIR/venv"

# 2. Python packages
echo "[2/3] Installing Python packages..."
pip install openai-whisper Pillow numpy tqdm
echo "  Packages installed."

# 3. Logo
echo "[3/3] Setting up assets..."
LOGO_DST="$SCRIPT_DIR/assets/logo.gif"
GVFS="/run/user/1000/gvfs/smb-share:server=192.168.53.240,share=storage,user=paul"

if [ -f "$GVFS/thefiberdad.gif" ]; then
    cp "$GVFS/thefiberdad.gif" "$LOGO_DST" && echo "  Logo copied."
elif [ -f "/mnt/truenas/thefiberdad.gif" ]; then
    cp "/mnt/truenas/thefiberdad.gif" "$LOGO_DST" && echo "  Logo copied."
elif [ -f "/mnt/nas-storage/Plex videos/thefiberdad.gif" ]; then
    cp "/mnt/nas-storage/Plex videos/thefiberdad.gif" "$LOGO_DST" && echo "  Logo copied."
else
    echo "  [WARN] Logo not found — add logo.gif to assets/ manually"
fi

echo ""
echo "=== Setup complete ==="
echo ""
echo "Paths:"
echo "  Input:  //192.168.53.240/storage/Videos for editing"
echo "  Output: //192.168.53.240/storage/Finished Video"
echo ""
echo "Usage (activate venv first):"
echo "  source $SCRIPT_DIR/venv/bin/activate"
echo "  python3 video_editor.py                    # process all pending"
echo "  python3 video_editor.py --watch            # watch for new videos"
echo "  python3 video_editor.py --file video.mp4   # single file"
echo "  python3 video_editor.py --model small      # better caption accuracy"
