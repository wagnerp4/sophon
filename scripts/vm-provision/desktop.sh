#!/usr/bin/env bash
# Runs inside the guest (Debian 13). Desktop stack for compositor work: a known-good compositor,
# a terminal, wlroots headers and a build toolchain. Safe to run again.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive

sudo dpkg --configure -a   # finish an install that was cut off
sudo apt-get update -qq
sudo apt-get install -y -qq --no-install-recommends -o Dpkg::Options::=--force-unsafe-io \
  sway foot grim wlr-randr kbd fonts-dejavu-core \
  build-essential meson ninja-build pkg-config git \
  libwlroots-0.18-dev wayland-protocols libxkbcommon-dev >/dev/null

mkdir -p "$HOME/desktop"
[[ -f "$HOME/desktop/compositor" ]] || echo sway >"$HOME/desktop/compositor"
cat >"$HOME/desktop/session" <<'EOS'
#!/bin/sh
# What the desktop session runs. Write the command for your own build into ~/desktop/compositor.
exec $(cat "$HOME/desktop/compositor")
EOS
chmod +x "$HOME/desktop/session"

# A login session on tty7 that owns the display. No [Install] section on purpose: it cannot be
# enabled at boot, so a broken compositor never blocks a reboot. ssh and the text console stay up.
sudo tee /etc/systemd/system/sophon-desktop.service >/dev/null <<EOS
[Unit]
Description=Sophon desktop session on tty7
After=systemd-user-sessions.service
Conflicts=getty@tty7.service

[Service]
User=$USER
PAMName=login
TTYPath=/dev/tty7
TTYReset=yes
TTYVHangup=yes
TTYVTDisallocate=yes
StandardInput=tty-fail
StandardOutput=journal
StandardError=journal
UtmpIdentifier=tty7
UtmpMode=user
Environment=XDG_SESSION_TYPE=wayland
Environment=WLR_RENDERER=pixman
Environment=WLR_NO_HARDWARE_CURSORS=1
ExecStartPre=+/usr/bin/chvt 7
ExecStart=$HOME/desktop/session
EOS
sudo systemctl daemon-reload

echo "desktop stack ready: $(sway --version), wlroots headers $(pkg-config --modversion wlroots-0.18)"
echo "start: sudo systemctl start sophon-desktop    stop: sudo systemctl stop sophon-desktop"
