#!/bin/bash
# Run on a Proxmox VE node, not in an LXC. Does not touch existing guests.
set -euo pipefail
HOSTNAME=zoomme-gateway
ONBOOT=1
if [[ ${1:-} == --empty && $# == 1 ]]; then
  HOSTNAME=zoomme-gateway-test
  ONBOOT=0
elif (( $# != 0 )); then
  echo "Usage: $0 [--empty]" >&2
  exit 2
fi
[[ $(id -u) == 0 ]] || { echo 'Run as root on Proxmox.' >&2; exit 1; }
for cmd in pct pvesh pvesm pveam; do command -v "$cmd" >/dev/null || { echo "Missing $cmd: not a Proxmox host" >&2; exit 1; }; done
ROOT=$(cd "$(dirname "$0")/.." && pwd)
echo 'Available storages:'
pvesm status
echo 'Available local container templates (choose a Debian 12 or 13 standard template):'
pveam list local || true
read -r -p 'Template volid (e.g. local:vztmpl/debian-12-standard_*.tar.zst; exact filename): ' TEMPLATE
[[ "$TEMPLATE" == *:vztmpl/debian-*standard* ]] || { echo 'Expected exact Debian standard template volid.' >&2; exit 1; }
pvesm path "$TEMPLATE" >/dev/null
read -r -p 'Rootfs storage ID [local-lvm]: ' STORAGE
STORAGE=${STORAGE:-local-lvm}
read -r -p 'LAN bridge [vmbr0]: ' BRIDGE
BRIDGE=${BRIDGE:-vmbr0}
ip link show "$BRIDGE" >/dev/null
CTID=$(pvesh get /cluster/nextid | tr -d '[:space:]')
[[ "$CTID" =~ ^[0-9]+$ ]] || { echo 'Could not determine unused CTID.' >&2; exit 1; }
if pct config "$CTID" >/dev/null 2>&1; then echo "CTID $CTID already exists; refusing." >&2; exit 1; fi
printf 'New CT %s: %s, Debian, 1 vCPU, 512 MiB RAM, 128 MiB swap, 4 GiB rootfs on %s, DHCP on %s.\n' "$CTID" "$HOSTNAME" "$STORAGE" "$BRIDGE"
read -r -p 'Create this new container? [y/N] ' CONFIRM
[[ "$CONFIRM" =~ ^[yY]$ ]] || exit 0
pct create "$CTID" "$TEMPLATE" --hostname "$HOSTNAME" --unprivileged 1 --cores 1 --memory 512 --swap 128 --rootfs "$STORAGE:4" --net0 "name=eth0,bridge=$BRIDGE,ip=dhcp" --onboot "$ONBOOT"
pct start "$CTID"
for i in $(seq 1 30); do
  if pct exec "$CTID" -- ip -4 route show default | grep -q '^default'; then break; fi
  sleep 2
done
pct exec "$CTID" -- ip -4 route show default | grep -q '^default' || { echo "CT $CTID created but has no default route; configure networking before installing." >&2; exit 1; }
if [[ $HOSTNAME == zoomme-gateway-test ]]; then
  printf 'Created empty CT %s. Current IPv4:\n' "$CTID"
  pct exec "$CTID" -- ip -4 -brief address
  exit 0
fi
pct exec "$CTID" -- mkdir -p /tmp/zoomme-deploy/gateway /tmp/zoomme-deploy/deploy
for f in gateway/server.py gateway/settings_store.py gateway/uploads.py gateway/configure.py deploy/install-in-lxc.sh deploy/configure-service.sh deploy/zoomme-gateway.service; do
  pct push "$CTID" "$ROOT/$f" "/tmp/zoomme-deploy/$f"
done
pct exec "$CTID" -- bash /tmp/zoomme-deploy/deploy/install-in-lxc.sh
pct exec "$CTID" -- rm -rf /tmp/zoomme-deploy
printf '\nCreated container %s. Current IPv4:\n' "$CTID"
pct exec "$CTID" -- ip -4 -brief address
printf '\nConfigure next:\n  pct enter %s\n  zoomme-configure\n' "$CTID"
