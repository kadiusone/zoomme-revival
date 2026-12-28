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

If you do not use the gateway signer, keep the existing workstation signing command above; no lock migration or frame service setting is needed. When using the signer, with or without the [HTTPS settings panel](gateway.md#lan-settings-panel-https), switch settings writers to `--gateway-signer` and upgrade all operator checkouts first (including those used for `status`); old scripts can reset the management directory ownership or read during publication. OTA still uses the workstation command below and the existing APK keystore.

- Stop settings/OTA publication and stop the frame gateway and panel during setup or upgrade. In the gateway container, create a non-login system user `zoomme-settings` (primary group `zoomme`), separate from the legacy `zoomme` user and nginx. Install the matching `gateway/server.py`, `gateway/uploads.py`, `gateway/settings_panel.py`, `gateway/settings_store.py` and, for the panel, `gateway/panel/` under `/opt/zoomme-gateway/`, all owned by root and not writable by service users. `uploads.py` supplies the frame's catalog reader and does not require Pillow unless the optional upload service is enabled. If using the panel, install `deploy/zoomme-settings.service` into `/etc/systemd/system/`. It uses group `www-data` for its socket and supplementary group `zoomme` for the settings store.
- Create `/etc/zoomme-settings/` as `root:root` mode `0755`, and its `private/` subdirectory as `zoomme-settings:zoomme` mode `0700`. Provision `private/key.pem` as `zoomme-settings:zoomme` mode `0600` using a controlled transfer of the **existing RSA management private key**, outside all served paths. Install `/etc/zoomme-settings/trusted.pem` as `root:root` mode `0644` from the exact public key embedded in the installed launcher (decode its Base64 DER SubjectPublicKeyInfo and export PEM). Verify the public fingerprint against the known installed build and compare it to the public key derived from the private key before serving. Keep the signer and TLS keys separate. Do not generate a replacement management key to fix a missing or mismatched key. Use separate synthetic trust for tests.
- Back up the signed state. Prepare the **existing** `/etc/zoomme-gateway/management/` as `zoomme-settings:zoomme` mode `2750` without replacing its files. The frame service needs group read on `settings.json`, `release.json` and APKs (`0640`); a `root:zoomme` settings file does not need to be re-owned. Create `.publish.lock` if absent; set `zoomme-settings:zoomme` mode `0640` (upgrade from `0600` **in place**), so the signer can lock for writing and the legacy `zoomme` service can lock for reading. Never remove or replace this inode while a reader or writer is active. Do not grant the signer access to the APK keystore or grant nginx access to the management key. The management key is also trusted for release signatures: compromise of the signer key is serious even though the panel has no OTA routes and cannot create an APK with the Android signing certificate.
- Add a systemd drop-in for `zoomme-gateway.service` (`systemctl edit zoomme-gateway.service`) with `[Service]` and `Environment=ZOOMME_SETTINGS_SIGNER=1` on separate lines. For a manually launched frame server, pass the same environment variable to `server.py`. **Do this even if you only publish from the CLI.** The setting opts the legacy settings route into a shared lock; a missing or unreadable lock makes that route unavailable rather than serving an uncoordinated snapshot. Reload systemd and start the frame gateway before resuming publication. Verify the frame service ID can read both the lock and the envelope, but not the key; verify the signer can read/write the lock, read its key and write the management directory.
- For the panel, write `/etc/zoomme-settings/panel.env` as `root:root` mode `0640` with `SETTINGS_AUTHORITY=settings.zoomme.home.arpa` (exact host; include `:port` only for a non-default HTTPS port). Start the panel only after validating the configuration. Do not expose it until the proxy ACL and certificate are verified. Verify that only the signer and proxy ID can open the private socket and that the proxy cannot read the key.

```sh
python3 tools/manage-frame.py --host root@pve.lan --ctid 123 --gateway-signer settings --slides 25
```

The panel and this CLI mode invoke the same settings publisher: validate the six settings, take the exclusive `.publish.lock`, verify the current `settings.json` against the pinned public key, and compare `previous_revision`. The publisher signs and verifies a strictly increasing `zoomme-settings-v1` revision. It syncs same-directory staging files for the new envelope and, if present, the exact old signed bytes, then atomically replaces `settings.json` and syncs the directory. A stale write returns HTTP 409 or a CLI error; re-read and review before retrying. Do not manually edit, delete or overwrite the active file while publishers are enabled.

### Recover after a settings write error

- **Not published** (HTTP `503 not_published`, signer helper exit `1`): either the failure preceded replacement or the signer atomically restored the old signed bytes (removed the new file on first publication) and synced the directory. The lock covers the entire rollback. Check the log phase and resolve permissions, storage, or key availability before retrying.
- **Uncertain** (HTTP `500 publication_unknown`, signer helper exit `4`): after a publication directory-sync error, either rollback failed or syncing the rollback failed. The live state may be old, new, or absent on first publication; a successful read does not prove which state survives a reboot. The panel and helper identify this case separately, and the gateway log or helper stderr records the attempted revision and failed phase. Do not retry blindly. Pause writers, check storage, and compare the current revision and values via the panel's **Check state on the gateway** action or `manage-frame.py ... status`. `status` shows the current revision as **Rewizja ustawień** and decodes the stored values; verify the manifest signature against the pinned key before using it as a recovery source (the panel's read already verifies it). After a lost connection, reconcile the same way before repeating a write.
- If state is corrupt or missing unexpectedly, preserve a copy of what remains for diagnosis and restore a verified backup in a maintenance window with readers and writers stopped and the lock inode retained. Do not simply restore older bytes and expect the frame to revert: it ignores older revisions. Once storage is healthy, republish the desired settings in a revision above the highest one the frame may have seen, including any uncertain attempted revision. The publisher uses the greater of the gateway epoch milliseconds and the current revision plus one; confirm it can exceed that high-water mark before retrying. If the mark is unknown or cannot safely be exceeded, stop and recover with the frame operator. Restore a missing signer key only from the matching protected backup or plan a launcher trust migration; never silently rotate to a different key.
- Staging files named `.settings-*` are not served. They are cleaned up on normal return and error paths; a cleanup I/O error is logged and a crash can leave debris. Inspect or remove leftovers only with publishers stopped (or under the exclusive lock); do not use them as backups without verifying them.

The settings panel never confirms application by the frame. It has no telemetry, OTA, or remote slideshow ordering (including **Losowy**). Sleep and wake follow the frame clock; modes and times appear only in the signed settings published at the gateway. The optional [photo section](gateway.md#photos-from-the-lan-panel) is independent of the settings form and signing service.

## Uploaded photo backup and recovery

- The upload catalog is `/var/lib/zoomme-gateway/uploads/catalog.sqlite3`, owned by `zoomme-uploads:zoomme` (`0640`). It stores UUIDs, input digests, names and baseline JPEG previews together. The administrative process doesn't need the settings key, signed settings, OTA files or the Immich credential. Do not mix this backup with the signer key, and do not copy staged originals. Treat names, previews and digests as private data.
- For a consistent backup, stop new uploads, let pending writes finish and read the complete library to confirm that storage recovered. Stop `zoomme-uploads` (and disable proxy writes during maintenance); verify `.visibility` is empty and no rollback journal remains. Copy `catalog.sqlite3` to protected backup storage after a successful SQLite `PRAGMA quick_check` (`ok`). Never discard a nonempty visibility marker or hot journal to force the service online. Back up the independent private Immich snapshot only if needed for restart during an outage; it is not an image backup.
- For restore, stop the frame gateway and upload service. Preserve the old directory for investigation. In a clean `2750` catalog directory owned by `zoomme-uploads:zoomme` on the same local filesystem, restore the verified database with owner/group and mode `0640`. Start the upload service to recreate its locks and staging subdirectory, and validate the list and a sample JPEG before resuming the frame service. Restoring preserves the UUIDs in that backup; newer uploads are not in it. A known-good photo appearing in the panel is not proof of playback. If a browser loses a response, refresh the library and resolve the exact input or UUID before attempting the mutation again; filenames are not identity.
- Immich unavailability, frame Wi-Fi loss, and upload storage unavailability are distinct. A matching complete Immich list may remain available during an upstream outage, but it does not substitute for uncached upstream preview bytes. Wi-Fi loss leaves only photos previously downloaded to the frame. If the gateway cannot confirm the catalog, keep the frame on its last usable cache rather than replacing that catalog with an incomplete one.

### ZM7WIFI acceptance after approval

In an approved test LAN, provision a ZM7WIFI, the HTTPS panel with its trusted certificate, and a working Immich album with a distinctive synthetic photo **I**. From a phone on that Wi-Fi, publish a different synthetic photo **U**. Record its ID and confirm it plays next to **I** after a successful refresh (separately from panel publication). Check **Sekwencyjnie** and **Losowy**, allow both kinds of JPEGs to download, disconnect frame Wi-Fi, restart the slideshow and observe both photos offline. Reconnect Wi-Fi and remove only the synthetic upload and album test data. Report physical results independently of synthetic host tests.

## Publish an app update

Increase `versionCode` and update `versionName` in `app/launcher/src/main/AndroidManifest.xml`, then build and publish:

```sh
./tools/build-launcher.sh
python3 tools/manage-frame.py --host root@pve.lan --ctid 123 publish
```

On the frame, tap a photo and select **Aktualizacje → Pobierz i zainstaluj**. Confirm in Android's installer. This flow updates the launcher APK over Wi-Fi. The frame checks the signed manifest, APK digest, package name, version and Android signing certificate.

The gateway serves these downloads over the local connection. Signed metadata protects integrity. Restrict HTTP to a trusted LAN because it provides no confidentiality for the bearer token or downloaded content.
