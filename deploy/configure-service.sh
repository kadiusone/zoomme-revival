#!/bin/bash
set -euo pipefail
[[ $(id -u) == 0 ]] || { echo 'Run as root in the gateway container.' >&2; exit 1; }
[[ $(hostname -s) == zoomme-gateway ]] || { echo 'Expected hostname zoomme-gateway.' >&2; exit 1; }
CONFIG=/etc/zoomme-gateway/config.json
DEFAULT_IP=$(ip -4 -o addr show scope global | awk 'NR==1 {sub(/\/.*/, "", $4); print $4}')
read -r -p "Gateway LAN address [${DEFAULT_IP:-enter address}]: " BIND
BIND=${BIND:-$DEFAULT_IP}
python3 - "$BIND" <<'PY'
import ipaddress,sys
ip=ipaddress.ip_address(sys.argv[1]);assert ip.version==4 and ip.is_private and not ip.is_loopback and not ip.is_unspecified, 'Use an assigned private IPv4 address'
PY
ip -o -4 addr show | awk '{print $4}' | cut -d/ -f1 | grep -Fxq "$BIND" || { echo 'Address is not assigned to this container.' >&2; exit 1; }
python3 /opt/zoomme-gateway/configure.py --config "$CONFIG"
[[ -f "$CONFIG" ]] || { echo 'No configuration created.' >&2; exit 1; }
chown root:zoomme "$CONFIG"
chmod 0640 "$CONFIG"
printf 'BIND_ADDRESS=%s\n' "$BIND" >/etc/zoomme-gateway/service.env
chmod 0644 /etc/zoomme-gateway/service.env
systemctl enable zoomme-gateway.service
systemctl restart zoomme-gateway.service
sleep 1
systemctl is-active --quiet zoomme-gateway.service
python3 - "$BIND" <<'PY'
import sys,urllib.request
with urllib.request.urlopen('http://'+sys.argv[1]+':8787/health',timeout=5) as r: print('Health:',r.read().decode())
PY
printf '\nFrame URL: http://%s:8787\n' "$BIND"
echo 'Reserve this address in DHCP and restrict TCP 8787 to the trusted LAN.'
