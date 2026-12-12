#!/usr/bin/env bash
set -euo pipefail

echo "Removing s360-tray..."
systemctl --user disable --now s360-tray.service 2>/dev/null || true
rm -f "${HOME}/.config/systemd/user/s360-tray.service"
systemctl --user daemon-reload 2>/dev/null || true
sudo rm -f /usr/local/bin/s360-tray
sudo rm -rf /usr/local/share/s360-tray

echo "Removing s360d..."
sudo systemctl disable --now s360d.service 2>/dev/null || true
sudo rm -f /etc/systemd/system/s360d.service /usr/local/bin/s360d
sudo systemctl daemon-reload

echo "Uninstalled s360d and s360-tray (nct6687d DKMS module left intact)."
