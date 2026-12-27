# Remote configuration and OTA

These commands target the Proxmox gateway deployment. Run them on a trusted workstation with SSH access to the Proxmox host for the gateway container. The examples use `root@pve.lan` and container 123. Substitute your own values.

## Prepare a build

Generate a management signing key once, before building the launcher:

```sh
mkdir -p .toolchain
(umask 077; set -C; openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 > .toolchain/management-private.pem)
./tools/deploy-launcher.sh
```

The build embeds only the management public key. The management private key signs settings and release descriptions. The separate APK keystore signs the Android app itself and allows Android to accept a replacement package. Keep both keys private and retain them for future builds. A build without a management key can still run the slideshow locally.

## Publish settings

```sh
python3 tools/manage-frame.py --host root@pve.lan --ctid 123 status
python3 tools/manage-frame.py --host root@pve.lan --ctid 123 settings \
  --schedule on --sleep 23:00 --wake 07:00 --fit whole --slides 20 --panel 30
```

Use `--schedule off` to disable sleep scheduling or `--fit crop` to fill the screen. Slide and panel durations are in seconds. Each publication synchronizes a full set of settings. Omitted values come from the last publication or from the initial defaults. The frame checks for changes about every 30 seconds while active.

## Enable the gateway settings signer

If the [HTTPS settings panel](gateway.md#lan-settings-panel-https) is disabled, use the existing workstation signing command above. If enabling the panel, switch settings writers to `--gateway-signer` and upgrade all operator checkouts first; old scripts can reset the management directory ownership. OTA still uses the workstation command below and the existing APK keystore.

- Stop settings/OTA publication during setup. In the gateway container, create a non-login system user `zoomme-settings` (primary group `zoomme`), separate from the legacy `zoomme` user and nginx. Install `gateway/settings_panel.py`, `gateway/settings_store.py` and `gateway/panel/` under `/opt/zoomme-gateway/`, with code and assets owned by root and not writable by service users. Install `deploy/zoomme-settings.service` into `/etc/systemd/system/`. The service uses group `www-data` for its socket and supplementary group `zoomme` to traverse the frame configuration directory.
- Create `/etc/zoomme-settings/` as `root:root` mode `0755`, and its `private/` subdirectory as `zoomme-settings:zoomme` mode `0700`. Provision `private/key.pem` as `zoomme-settings:zoomme` mode `0600` using a controlled transfer of the **existing RSA management private key**, outside all served paths. Install `/etc/zoomme-settings/trusted.pem` as `root:root` mode `0644` from the exact public key embedded in the installed launcher (decode its Base64 DER SubjectPublicKeyInfo and export PEM). Verify the public fingerprint against the known installed build and compare it to the public key derived from the private key before serving. Keep the signer and TLS keys separate. Do not generate a replacement management key to fix a missing or mismatched key. Use separate synthetic trust for tests.
- Back up the signed state. Prepare the **existing** `/etc/zoomme-gateway/management/` as `zoomme-settings:zoomme` mode `2750` without replacing its files. The existing frame service needs group read on `settings.json`, `release.json` and APKs (`0640`). Prepare `.publish.lock` as `zoomme-settings:zoomme` mode `0600`, in place if it already exists; never remove or replace a lock inode while writers are running. Do not grant the signer access to the APK keystore or grant nginx access to the management key. The management key is also trusted for release signatures: compromise of the signer key is serious even though the panel has no OTA routes and cannot create an APK with the Android signing certificate.
- Write `/etc/zoomme-settings/panel.env` as `root:root` mode `0640` with `SETTINGS_AUTHORITY=settings.zoomme.home.arpa` (exact host; include `:port` only for a non-default HTTPS port). After validating the configuration, reload systemd and start the panel service. It must not be exposed until the proxy ACL and certificate are verified. Test the service ID can read its own key and write the management directory, the legacy ID can read the envelope but neither the key nor the socket, and the proxy ID can open the private socket but not the key.

```sh
python3 tools/manage-frame.py --host root@pve.lan --ctid 123 --gateway-signer settings --slides 25
```

The panel and this CLI mode invoke the same settings publisher: validate the six settings, take `.publish.lock`, verify the current `settings.json` using the pinned public key, and compare `previous_revision`. Publication generates a strictly increasing revision and signs `zoomme-settings-v1` using OpenSSL's RSA PKCS#1 v1.5 / SHA-256, verifies the new signature against the same key, syncs a same-directory temporary file, renames it atomically, and syncs the directory. A stale write returns HTTP 409 in the panel or a CLI error; re-read and review before retrying. Do not manually edit, delete or overwrite the active settings file while any publisher is enabled.

If the signer is missing or fails before replacement, the old signed file remains in place. Resolve permissions, storage, key mismatch or key availability before retrying. A connection loss or failure to sync the directory after replacement leaves an uncertain result: inspect the signed current state before retrying. If on-disk state is corrupt, stop writers, keep a copy for diagnosis and restore a verified backup under the same ownership and lock maintenance window. Restoring an older revision alone does not roll back an already updated frame; republish the desired values in a new revision above the highest revision ever seen (if that high-water mark cannot be established, stop and recover with the frame operator). Key loss requires restoring the matching private key from protected backup or planning a launcher trust migration; never silently rotate to a different key.

The panel never confirms application by the frame. It has no telemetry, OTA, photo uploads, or remote slideshow ordering (including **Losowy**). Sleep and wake follow the frame clock; modes and times appear only in the signed settings published at the gateway.

## Publish an app update

Increase `versionCode` and update `versionName` in `app/launcher/src/main/AndroidManifest.xml`, then build and publish:

```sh
./tools/build-launcher.sh
python3 tools/manage-frame.py --host root@pve.lan --ctid 123 publish
```

On the frame, tap a photo and select **Aktualizacje → Pobierz i zainstaluj**. Confirm in Android's installer. This flow updates the launcher APK over Wi-Fi. The frame checks the signed manifest, APK digest, package name, version and Android signing certificate.

The gateway serves these downloads over the local connection. Signed metadata protects integrity. Restrict HTTP to a trusted LAN because it provides no confidentiality for the bearer token or downloaded content.
