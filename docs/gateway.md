# Gateway setup

The frame connects to the gateway and the gateway connects to Immich. The gateway uses Python 3.9 or later; the optional photo upload service also uses the distro's security-maintained Pillow (Debian package `python3-pil`). Keep the service on a trusted LAN and restrict access to the frame or trusted devices. Plain LAN HTTP exposes bearer tokens and photo previews to anyone who can observe the traffic.

## Run locally

Create an Immich album containing the photos for the frame. Create a key with `album.read` and `asset.view`. Immich 4 also needs `asset.read` to enumerate album photos through its timeline API.

```sh
python3 gateway/configure.py
python3 gateway/server.py --bind GATEWAY_LAN_IP --port 8787
```

Enter your Immich URL and the exact album name or UUID, then paste the API key into the hidden prompt. On the frame, enter the gateway URL and the generated frame token under **Immich**. Keep the Immich key on the server. Replacing the gateway configuration generates a new frame token.

The frame caches up to 60 previews or 64 MiB after viewing them. Offline playback uses those cached files. An album that has never been loaded needs a network connection.

## Slideshow refresh, cache and offline

- The bearer-protected `GET /v1/photos` keeps Immich order and appends panel uploads in publication order. `GET /v1/photo/{id}` serves Immich previews or the upload JPEG under the same wire contract. The upload extension does not require changing the launcher. Sequential and shuffle modes consume the same manifest.
- The gateway checks the entire Immich enumeration before selecting photos. It requires a non-negative integer `assetCount` and exactly that many assets with distinct UUIDs (case-insensitive), counting videos as well. With Immich 4.0.0, a positive count requires all timeline buckets and their declared row counts to match; zero without inline `assets` is authoritative and needs no timeline request. Legacy inline responses (verified against Immich 2.4.0) must include both `assets` and `assetCount`, even for an empty album. A response without a count is not considered complete. Immich's timeline routes are internal; recheck the contract when upgrading Immich.
- A genuinely empty Immich album is valid. The manifest still includes any uploads; only a completely empty combined list is reported as **"Album jest pusty."**
- A malformed or incomplete Immich enumeration is treated as an upstream failure: it does not replace a matching snapshot, because a successful partial manifest would make the legacy frame delete valid cached previews. If Immich is unavailable, the gateway can combine the last complete Immich list for the same endpoint, album and API credential with the current uploads. The systemd unit stores this list in `/var/lib/zoomme-immich/album.json` (private; `--snapshot` for manual runs). No matching snapshot, explicit upstream access denial, or unreadable upload catalog returns an error, not a partial HTTP 200. Cached Immich IDs do not make new Immich image bytes available during an outage. A complete later refresh replaces the previous snapshot, including with a genuinely empty album.
- If Wi-Fi is down, the gateway is unreachable or a refresh fails, the frame falls back to the photos already in its local cache and reports **"Odtwarzam z cache (brak połączenia z gateway)."** If there is no cache either, it reports **"Brak połączenia z gateway i pusty cache."** Unviewed previews may not be cached. A successfully published or deleted upload does not prove that the frame has downloaded or removed its copy.
- The frame stores the ordering preference locally.
- Auto-advance skips unreadable photos and retries them after a catalogue refresh.

## Proxmox

### Install, adopt or upgrade the full gateway

Run `deploy/zoomme-deploy` as root **on the Proxmox node that owns the CT**, using a trusted checkout of the installer. It doesn't create the CT or install OS packages. Use a dedicated, unprivileged Debian 12/13 LXC with a local root filesystem (no additional mount points), systemd, a reserved RFC1918 IPv4 address, and sufficient space for the staged code, a protected backup and SQLite recovery. In a new CT, with external ingress blocked, install `python3 python3-pil nginx openssl ca-certificates iproute2` using APT; the standard Debian utilities (`install`, `cp`, `getent`, `runuser`, `useradd`, `groupadd`, `usermod`) must be available. The host needs Python 3, `pct` and `pveversion`. `bash deploy/proxmox-create.sh --empty` can provision a separate `zoomme-gateway-test` CT (one core, 512 MiB RAM, 4 GiB disk). Don't reuse the production hostname on the same DHCP/DNS network.

**Create the public bundle** from the trusted release checkout, with no secrets or Android artifacts. Run `tar --format=ustar -czf /path/to/zoomme-gateway.tar.gz $(deploy/zoomme-deploy files)` with GNU tar from the checkout root. On macOS use GNU tar (`gtar`), or disable AppleDouble metadata with `COPYFILE_DISABLE=1` when using the system tar. Transfer the bundle to the host as a root-owned regular file with no group/other write permission. Obtain its expected SHA-256 separately from the trusted release operator; don't treat a checksum delivered by an untrusted artifact source as proof of authenticity. This format is deliberately limited to the exact listed files and a 256 KiB compressed/2 MiB expanded release. Bundles for `upgrade` must be backward-compatible with the current gateway's state and must not run a data migration.

**Fresh CT inputs.** Place all seven files below into `/root/zoomme-bootstrap/` in the CT (`root:root`, `0700` directory, `0600` files). Use synthetic credentials and trust for a test CT. Do not copy the production signer or leaf key into a lab. Files are supplied separately via a controlled transfer; do not put their contents in shell commands, deployment logs or the public bundle.

| File | Contents |
| --- | --- |
| `config.json` | [Gateway config](../gateway/config.example.json) with `immich_url`, `album`, `immich_api_key` and a random `frame_token` (at least 24 printable ASCII characters; the existing interactive configurator generates 32 hex characters). |
| `panel.json` | E.g. `{"authority":"zoomme-test.home.arpa","allow":["192.168.10.109/32","192.168.40.0/24"]}` with your actual dedicated DNS/SAN and explicit trusted admin IPv4 CIDRs. Include the CT's exact IP (`/32`) for its local health probe. Omit `:443`; add `:port` for another HTTPS port. |
| `signer-key.pem` | RSA management private key corresponding to the public key embedded in the intended launcher. |
| `trusted.pem` | The exact embedded management public key in PEM. Verify the fingerprint independently against the installed launcher as described in [remote management](remote-management.md#enable-the-gateway-settings-signer). |
| `tls-key.pem` | Unencrypted private key for the dedicated HTTPS leaf, not the CA key. |
| `fullchain.pem` | Leaf followed by the required intermediate certificates; explicit exact DNS SAN for the panel authority. |
| `ca.pem` | The trusted HTTPS root (or trust bundle) for health verification. Install the trusted CA on admin clients as well. |

**Apply from the node.** Independently verify the test CT's node, ID, hostname, reserved IPv4 and `/etc/machine-id` before setting `NODE`, `IP`, `MACHINE_ID`, `BUNDLE` and `DIGEST`. For CT 109, keep the hostname `zoomme-gateway-test` in both Proxmox and Debian:

```sh
deploy/zoomme-deploy install --node "$NODE" --ctid 109 --ct-hostname zoomme-gateway-test \
  --ip "$IP" --machine-id "$MACHINE_ID" --bundle "$BUNDLE" --sha256 "$DIGEST" --dry-run
# Repeat the same command without --dry-run to apply.
```

- `install` requires an empty dedicated CT (OS packages and the bootstrap directory are not a gateway installation). It creates the documented service accounts, files and LAN-only HTTPS listener; removes only the Debian default-enabled nginx site, and enables the four services. A fresh-install nginx drop-in retries a failed start after five seconds, allowing for delayed DHCP; the configured IP must still be a fixed reservation (or a static address). Adoption leaves the existing nginx boot policy unchanged. Keep the externally managed ingress guard active until verification succeeds. Store the bootstrap inputs securely, then remove the extra in-CT bootstrap copy after commissioning and making a protected recovery copy. The frame still uses `http://GATEWAY_LAN_IP:8787` with its bearer token.
- `adopt` targets a healthy **full** manual deployment (all four services enabled, regular service files and both frame drop-in settings as documented below, standard state paths, private static nginx TLS paths). Put the panel's public trust anchor in `/etc/zoomme-settings/deploy-ca.pem` as root, and allow only the CT's exact IP for the local probe if it is not already allowed. Use the same command syntax with `adopt`. Adoption takes a maintenance backup and records the existing installation; it doesn't replace code, TLS identities, the nginx configuration, credentials or state. If release files differ, the journal calls the existing installation `adopted-manual`. An incomplete legacy gateway is not automatically converted.
- `upgrade` targets a managed installation, takes a consistent backup and replaces only the allowlisted code, panel assets, legacy configuration helper and three service unit files. It does not replace drop-ins or nginx configuration. An exact match of the verified release and working runtime is a no-op. The default expected hostname is `zoomme-gateway`; keep `--ct-hostname zoomme-gateway-test` for every operation on CT 109.
- Dry-run verifies target, archive, applicable input files, operation and space, without writing deployment files or making live HTTP requests. It does not guarantee that nginx or systemd will start or that the live TLS/API checks will pass. Use [maintenance and recovery](remote-management.md#gateway-deployment-maintenance-and-recovery) for the ingress guard, test and rollback procedure.

For the legacy frame-only setup, `bash deploy/proxmox-create.sh` without `--empty` still installs the old minimal service; run `zoomme-configure` in that CT. Do not run that interactive helper on a managed installation just to upgrade it: doing so replaces its frame token. Do not forward port 8787 from the Internet.

## LAN settings panel (HTTPS)

This is an opt-in setup for a modern phone or desktop browser. It does not change the frame's existing HTTP URL, bearer token, port 8787, or album, settings, and OTA reads. The browser does not receive a frame or Immich token. There is no account: **anyone who can reach the trusted admin LAN can change settings**. Keep guests, IoT, VPN peers and other networks outside that boundary unless deliberately trusted.

1. Pick a reserved LAN IP, a DNS name such as `settings.zoomme.home.arpa`, the admin source CIDR(s), and the HTTPS port. Use local DNS and bind only the dedicated LAN listener. Restrict ingress at the router/firewall or VLAN boundary as well. Do not port-forward either service to the WAN; do not allow guest traffic via a router that translates it into an allowed source address. The example uses IPv4 only; leave IPv6 closed unless you deliberately configure a separate IPv6 listener, CIDRs and firewall rules.
2. Obtain a server certificate with a SAN for the exact DNS name. For a private CA, keep the CA private key off the gateway and install only its root certificate in each admin device/browser's trust store; put the server chain and TLS private key at the configured nginx paths (TLS key root-only, `0600`). Do not bypass browser certificate warnings. Renew the leaf before expiry, install the new chain and key, run `nginx -t`, reload nginx, and confirm the new expiry and hostname from an admin browser. When changing CAs, distribute the replacement root before switching the leaf. Do not change trust or TLS on Android for this panel.
3. Use a dedicated gateway with nginx/OpenSSL and follow [the signer and CLI setup](remote-management.md#enable-the-gateway-settings-signer). Install [the sample nginx configuration](../deploy/zoomme-settings.nginx.example.conf) inside the `http` context after replacing its example IP/port, server name, certificate paths and allowlist. On this listener do not configure real-IP rewriting, PROXY protocol, competing virtual hosts, or upstream proxies: the rule must see the actual client address. Use a dedicated nginx worker identity (the unit uses group `www-data`; do not share that account/group with other local apps). Check `nginx -t` before enabling the listener.
4. nginx serves HTTPS only and proxies only the panel and its admin endpoints. The signer and optional upload processor each listen on their own private Unix socket, not TCP. Check the socket directories are `0750`, sockets are `0660`, and only the intended service and proxy group have access (`ss -lx` and `ss -ltn`); never forward either socket via another listener. Check from an allowed client (trusted HTTPS certificate and save succeeds), from a denied network (unreachable or HTTP 403), and on the frame port (no panel; existing bearer reads still work). Test real frame polling and the OTA menu before rollout.

The settings endpoint compares the exact `Host` with the configured HTTPS authority. For writes it requires `POST`, the exact HTTPS `Origin`, JSON, a same-origin custom header, and same-origin Fetch Metadata when supplied. No cookies or CORS are needed. Client forwarding headers cannot grant access. These checks protect against ordinary cross-origin browser requests; they are not authentication for clients already inside the allowed network.

When using the gateway signer (even CLI-only), enable the [shared settings lock on the frame service](remote-management.md#enable-the-gateway-settings-signer) before resuming writes. Authenticated frame settings reads and panel reads wait for publication or rollback, so the frame cannot cache a revision that is then successfully rolled back. The legacy response format, bearer check, and OTA/other routes are unchanged. Without a signer, no lock configuration is required. If the panel reports an uncertain outcome, **Check state on the gateway** (`Sprawdź stan na gatewayu`) before retrying; the resulting read is not proof of disk durability or frame application. Follow the [recovery procedure](remote-management.md#recover-after-a-settings-write-error).

## Photos from the LAN panel

Use **Zdjęcia z panelu** to choose several static JPEG or PNG files on a modern phone or desktop. Animated PNGs are rejected. The gateway keeps **only a baseline RGB JPEG preview**, not the original. It applies orientation, strips source image metadata, flattens transparency onto white and preserves proportions within 1920 × 1080 pixels and 2,000,000 bytes. Keep your own originals. Anybody in the trusted admin LAN can list, upload and delete gateway-owned uploads; there is no per-user ownership, and the panel cannot modify Immich photos. If the result is unknown, read the library before retrying. An exact input SHA-256 match returns the existing UUID; filenames are not proof that an upload landed. Deletion affects future catalogs, not the frame's existing offline copy.

In **Zdjęcia dodane z panelu**, select a thumbnail to view the stored JPEG at a larger size. Select **Usuń…** in the preview to open the deletion confirmation for that photo.

Limits: 12 MiB and 24,000,000 pixels per input; 20 files and 64 MiB total per batch; one staged batch and one decoder at a time; 64 MiB staging payload; up to 500 previews and 1 GiB of live JPEG data. The per-preview cap also bounds the combined maximum. Writes reserve filesystem allocation and SQLite journal/transaction overhead and leave at least 512 MiB available to the service; concurrent external disk users may still cause I/O errors. Deleted SQLite pages are reused, so deleting an upload frees logical library capacity but need not shrink the database file. Keep the application and security updates current.

### Enable the photo service on the gateway

On the dedicated Debian gateway, after taking backups and stopping both panel and frame services for maintenance:

1. Install `python3-pil`. Install the matching `gateway/server.py`, `gateway/uploads.py`, `gateway/upload_panel.py`, updated settings panel files and current `deploy/zoomme-gateway.service` and [`deploy/zoomme-uploads.service`](../deploy/zoomme-uploads.service) as root. The Python and panel assets under `/opt/zoomme-gateway` must not be writable by service users. The plain gateway installation does not start the upload service automatically.
2. Create the non-login `zoomme-uploads` system user with primary group `zoomme-photo-proxy` (create the system group first). Add **only** the dedicated nginx worker user, typically `www-data`, to `zoomme-photo-proxy`; restart nginx workers after changing groups. Do not add the photo user to `zoomme`, `www-data` or any signer group. Provision `/var/lib/zoomme-gateway/uploads` as `zoomme-uploads:zoomme`, mode `2750` (`install -d -o zoomme-uploads -g zoomme -m 2750 …`). Ensure the two services can traverse the parent directory without granting directory listing or write access to other users. The setgid directory gives the `zoomme` frame process read access to `catalog.sqlite3` and `.visibility` (`0640`); the frame unit mounts the directory read-only. The `staging` subtree is owner-only. Keep all of this on one local filesystem supporting advisory locks, atomic journal updates and `fsync`; do not serve or symlink it from a webroot.
3. Use the same `SETTINGS_AUTHORITY` as the signer service. The optional proxy route in the [nginx sample](../deploy/zoomme-settings.nginx.example.conf) is only for `/api/uploads` and `/api/uploads/{uuid}`; the body limit is 64 MiB plus a bounded binary envelope, and request buffering is disabled. The original 4 KiB settings limit remains. Upload routes require the exact `Host`, the same-origin marker and (for writes) the exact HTTPS `Origin`; cross-origin Fetch Metadata, unsupported methods and body encodings are rejected, with no CORS, cookies or bearer. Leave the recipe for TLS and trusted LAN ACL unchanged. Never add these routes to the frame port.
4. Set `Environment=ZOOMME_UPLOADS=/var/lib/zoomme-gateway/uploads` in the frame gateway systemd drop-in (leave `ZOOMME_SETTINGS_SIGNER` as previously configured). Reload systemd, start `zoomme-uploads` and check its Unix socket and database modes, then restart the frame service and validated HTTPS proxy. Back out by first restoring service and catalog settings in a maintenance window: a successful Immich-only manifest will remove upload IDs from the frame cache. Do not point the running frame at an empty replacement catalog or disable uploads as an outage workaround.

The photo process has no access to the signer, signer socket, management/OTA files, Immich credentials or IP sockets. A complete batch must be received before decoding; each image is independently verified and published in a durable SQLite transaction. If a batch response is interrupted, some preview transactions may have committed; refresh the list before manually repeating anything. A dirty storage marker prevents the frame from seeing uncertain state until the upload service recovers the journal and syncs storage. Startup removes abandoned staging files. For backup/restore and the separate physical acceptance procedure, see [remote management](remote-management.md#uploaded-photo-backup-and-recovery).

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

### Use a dashboard view as the panel

Create an editable Home Assistant dashboard with an explicit URL path, such as `dashboard-ramka`. Give each view a URL path, such as `panel` or `history`. The launcher shows tabs for views containing supported cards and opens the configured starting view first.

Install `websockets` 15.x for the gateway's Python interpreter (`apt install python3-websockets` on Debian 13). Add this optional property inside the existing `home.json` object and restart the gateway service. Keep the existing `url`, `token`, and `rooms` properties.

```json
"dashboard": {
  "path": "dashboard-ramka",
  "view": "panel",
  "entities": [
    "sensor.living_room_temperature",
    "sensor.living_room_humidity"
  ],
  "lights": [
    "light.living_room"
  ]
}
```

The gateway keeps the Home Assistant credential server-side and allows only the configured sensor and light entities. The credential needs read permission for sensors and their recorded history, and control permission for lights used by Button cards. When you add an entity to either list, restart the gateway before using it on the frame.

| Card | Supported behavior |
| --- | --- |
| Tile (`tile`) | Shows the name, value, and unit of a configured `sensor.*` or `binary_sensor.*`. Tap a temperature or humidity tile to open a full-screen 24-hour chart. Use **Wróć do widoku** to return to the same tab. |
| History graph (`history-graph`) | Shows the first configured sensor in the card's entity list. Set `hours_to_show` from 1 to 168 hours. Tap the chart for full-screen view. Home Assistant's Recorder supplies the data. |
| Grid (`grid`) | Groups supported cards in one to four columns. Set `columns` and `square` in the card editor. The launcher supports one level of grid grouping. |
| Button (`button`) | Controls a configured `light.*` entity. Set `show_name` and `show_icon` for name only, icon only, or both. The state label appears in all three modes. Supported tap actions are `toggle`, `light.turn_on`, and `light.turn_off` for the card entity. |

Open or reopen the panel to load the latest layout and current readings. After a successful light action, the frame updates the state on the visible buttons for that light. The slideshow resumes after the configured inactivity interval.

The launcher bundles Material Design Icons from `@mdi/font` 7.4.47. See the [upstream notice](../app/launcher/src/main/assets/mdi/LICENSE) and the [Apache 2.0 license](../app/launcher/src/main/assets/mdi/APACHE-2.0.txt).
