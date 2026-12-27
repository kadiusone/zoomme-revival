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

## Publish an app update

Increase `versionCode` and update `versionName` in `app/launcher/src/main/AndroidManifest.xml`, then build and publish:

```sh
./tools/build-launcher.sh
python3 tools/manage-frame.py --host root@pve.lan --ctid 123 publish
```

On the frame, tap a photo and select **Aktualizacje → Pobierz i zainstaluj**. Confirm in Android's installer. This flow updates the launcher APK over Wi-Fi. The frame checks the signed manifest, APK digest, package name, version and Android signing certificate.

The gateway serves these downloads over the local connection. Signed metadata protects integrity. Restrict HTTP to a trusted LAN because it provides no confidentiality for the bearer token or downloaded content.
