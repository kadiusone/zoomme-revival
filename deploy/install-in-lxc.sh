#!/bin/bash
# Install only inside a dedicated Debian LXC; no Immich changes.
set -euo pipefail
[[ $(id -u) == 0 ]] || { echo 'Run as root inside the container.' >&2; exit 1; }
[[ $(hostname -s) == zoomme-gateway ]] || { echo 'Refusing: expected hostname zoomme-gateway.' >&2; exit 1; }
ROOT=$(cd "$(dirname "$0")/.." && pwd)
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends python3 ca-certificates iproute2
getent group zoomme >/dev/null || groupadd --system zoomme
id zoomme >/dev/null 2>&1 || useradd --system --gid zoomme --home-dir /var/lib/zoomme-gateway --create-home --shell /usr/sbin/nologin zoomme
install -d -m 0755 /opt/zoomme-gateway
install -d -m 0750 -o root -g zoomme /etc/zoomme-gateway
install -m 0644 "$ROOT/gateway/server.py" "$ROOT/gateway/settings_store.py" "$ROOT/gateway/configure.py" "$ROOT/gateway/uploads.py" /opt/zoomme-gateway/
install -m 0644 "$ROOT/deploy/zoomme-gateway.service" /etc/systemd/system/zoomme-gateway.service
install -m 0755 "$ROOT/deploy/configure-service.sh" /usr/local/sbin/zoomme-configure
systemctl daemon-reload
echo 'Gateway installed. Run zoomme-configure in this container to configure the album and start it.'
