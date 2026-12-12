#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

echo "Installing s360d (system daemon)..."
sudo install -m 755 s360d.py /usr/local/bin/s360d
sudo install -m 644 systemd/s360d.service /etc/systemd/system/s360d.service
sudo systemctl daemon-reload
sudo systemctl enable --now s360d.service
sudo systemctl restart s360d.service

echo "Installing s360-tray (top-bar widget)..."
sudo install -d -m 755 /usr/local/share/s360-tray
sudo install -m 644 assets/s360-fan-symbolic.svg /usr/local/share/s360-tray/s360-fan-symbolic.svg
sudo install -m 755 s360-tray.py /usr/local/bin/s360-tray
install -d -m 755 "${HOME}/.config/systemd/user"
install -m 644 systemd/s360-tray.service "${HOME}/.config/systemd/user/s360-tray.service"
systemctl --user daemon-reload
systemctl --user enable --now s360-tray.service
systemctl --user restart s360-tray.service

echo "Done."
systemctl is-active s360d.service
systemctl --user is-active s360-tray.service
