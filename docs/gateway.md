# Gateway setup

The frame connects to the gateway and the gateway connects to Immich. Python 3.9 or later is sufficient. Keep the service on a trusted LAN and restrict access to the frame or trusted devices. Plain LAN HTTP exposes bearer tokens and photo previews to anyone who can observe the traffic.

## Run locally

Create an Immich album containing the photos for the frame. Create a key with `album.read` and `asset.view`. Immich 4 also needs `asset.read` to enumerate album photos through its timeline API.

```sh
python3 gateway/configure.py
python3 gateway/server.py --bind GATEWAY_LAN_IP --port 8787
```

Enter your Immich URL and the exact album name or UUID, then paste the API key into the hidden prompt. On the frame, enter the gateway URL and the generated frame token under **Immich**. Keep the Immich key on the server. Replacing the gateway configuration generates a new frame token.

The frame caches up to 60 previews or 64 MiB after viewing them. Offline playback uses those cached files. An album that has never been loaded needs a network connection.

## Slideshow refresh, cache and offline

- A refresh that returns an empty album is reported as **"Album jest pusty."** — this is a successful, distinct outcome from a network or parse error.
- When the gateway is unreachable or the album cannot be parsed, the frame falls back to the photos available in the local cache and reports **"Odtwarzam z cache (brak połączenia z gateway)."** If there is no cache either, it reports **"Brak połączenia z gateway i pusty cache."**
- The frame stores the ordering preference locally.
- Auto-advance skips unreadable photos and retries them after a catalogue refresh.

## Proxmox

The helper script installs the gateway in a dedicated Debian 12 or 13 LXC. Copy this repository to the Proxmox host and run `bash deploy/proxmox-create.sh` as root. Select the local Debian template, container storage and LAN bridge. The script creates an unprivileged 1-core container with 512 MiB RAM and 4 GiB disk.

Once the container is running, run `pct enter CTID` on the host and then `zoomme-configure` inside the container. Enter the LAN address, the Immich endpoint and album details. The systemd service listens on port 8787. Use a fixed DHCP reservation for the gateway and avoid forwarding port 8787 from the Internet.

## LAN settings panel (HTTPS)

This is an opt-in setup for a modern phone or desktop browser. It does not change the frame's existing HTTP URL, bearer token, port 8787, or album, settings, and OTA reads. The browser does not receive a frame or Immich token. There is no account: **anyone who can reach the trusted admin LAN can change settings**. Keep guests, IoT, VPN peers and other networks outside that boundary unless deliberately trusted.

1. Pick a reserved LAN IP, a DNS name such as `settings.zoomme.home.arpa`, the admin source CIDR(s), and the HTTPS port. Use local DNS and bind only the dedicated LAN listener. Restrict ingress at the router/firewall or VLAN boundary as well. Do not port-forward either service to the WAN; do not allow guest traffic via a router that translates it into an allowed source address. The example uses IPv4 only; leave IPv6 closed unless you deliberately configure a separate IPv6 listener, CIDRs and firewall rules.
2. Obtain a server certificate with a SAN for the exact DNS name. For a private CA, keep the CA private key off the gateway and install only its root certificate in each admin device/browser's trust store; put the server chain and TLS private key at the configured nginx paths (TLS key root-only, `0600`). Do not bypass browser certificate warnings. Renew the leaf before expiry, install the new chain and key, run `nginx -t`, reload nginx, and confirm the new expiry and hostname from an admin browser. When changing CAs, distribute the replacement root before switching the leaf. Do not change trust or TLS on Android for this panel.
3. Use a dedicated gateway with nginx/OpenSSL and follow [the signer and CLI setup](remote-management.md#enable-the-gateway-settings-signer). Install [the sample nginx configuration](../deploy/zoomme-settings.nginx.example.conf) inside the `http` context after replacing its example IP/port, server name, certificate paths and allowlist. On this listener do not configure real-IP rewriting, PROXY protocol, competing virtual hosts, or upstream proxies: the rule must see the actual client address. Use a dedicated nginx worker identity (the unit uses group `www-data`; do not share that account/group with other local apps). Check `nginx -t` before enabling the listener.
4. nginx serves HTTPS only and proxies only the panel and its settings endpoint. The dedicated backend listens on a private Unix socket, not TCP. Check the socket directory is `0750`, socket is `0660`, and only the signer and nginx group have access (`ss -lx` and `ss -ltn`); never forward the socket via another listener. Check from an allowed client (trusted HTTPS certificate and save succeeds), from a denied network (unreachable or HTTP 403), and on the frame port (no panel; existing bearer reads still work). Test real frame polling and the OTA menu before rollout.

The settings endpoint compares the exact `Host` with the configured HTTPS authority. For writes it requires `POST`, the exact HTTPS `Origin`, JSON, a same-origin custom header, and same-origin Fetch Metadata when supplied. No cookies or CORS are needed. Client forwarding headers cannot grant access. These checks protect against ordinary cross-origin browser requests; they are not authentication for clients already inside the allowed network.

When using the gateway signer (even CLI-only), enable the [shared settings lock on the frame service](remote-management.md#enable-the-gateway-settings-signer) before resuming writes. Authenticated frame settings reads and panel reads wait for publication or rollback, so the frame cannot cache a revision that is then successfully rolled back. The legacy response format, bearer check, and OTA/other routes are unchanged. Without a signer, no lock configuration is required. If the panel reports an uncertain outcome, **Check state on the gateway** (`Sprawdź stan na gatewayu`) before retrying; the resulting read is not proof of disk durability or frame application. Follow the [recovery procedure](remote-management.md#recover-after-a-settings-write-error).

## Home Assistant panel

Place a `home.json` file next to the gateway configuration. Use the following structure with your own HTTPS URL, Home Assistant access token and sensor entity IDs:

```json
{
  "url": "https://home-assistant.example.com",
  "token": "REPLACE_WITH_A_HOME_ASSISTANT_TOKEN",
  "rooms": [
    {
      "label": "Living room",
      "temperature": "sensor.living_room_temperature",
      "humidity": "sensor.living_room_humidity"
    }
  ]
}
```

Restrict the file to the gateway service account. In the Proxmox container use `/etc/zoomme-gateway/home.json`, owned by `root:zoomme` with mode `0640`. Restart the service after editing. The gateway renders only the configured sensor readings from Home Assistant. Its Home Assistant credential stays on the server.
