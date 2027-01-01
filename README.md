# Zoom.me Revival

Zoom.me Revival turns the discontinued Zoom.me ZM7WIFI into a local photo frame. It runs a native Android launcher on the original Android 4.2.2 firmware and uses a small Python gateway to read a selected Immich album.

- Start the slideshow automatically when the launcher opens. Previously viewed photos can play from the on-device cache when Wi-Fi is down.
- Choose between edge-to-edge cropping and an uncropped image on a blurred background.
- Tap a photo to open an optional Home Assistant dashboard with sensor readings, charts, tabs, and light controls. The slideshow returns after inactivity.
- Set daily screen sleep and wake times. The schedule operates while the device remains powered.
- Publish signed settings and app updates through the gateway. Android asks for confirmation before installing an update.

## Get started

1. [Build and install the launcher](docs/build.md).
2. [Run the gateway and connect Immich](docs/gateway.md).
3. Optionally [configure the Home Assistant panel](docs/gateway.md#home-assistant-panel).
4. Optionally [enable remote configuration and OTA](docs/remote-management.md).
5. Optionally [enable the LAN-only HTTPS settings panel](docs/gateway.md#lan-settings-panel-https).
6. Optionally [enable photos from the LAN panel](docs/gateway.md#photos-from-the-lan-panel). Select JPEG or PNG files (12 MiB/24 MP per file, 20 files/64 MiB per batch). The gateway saves only JPEG previews, appends them after the Immich album and does not change anything in Immich. [Back up the catalog separately](docs/remote-management.md#uploaded-photo-backup-and-recovery).

The launcher interface currently uses Polish. This repository targets the ZM7WIFI and Android API 17. The changes install as an Android app with a companion gateway. The original system and vendor launcher stay on the device.

## Slideshow order

The frame offers a persistent slideshow ordering setting with Polish labels:

- **Sekwencyjnie** (sequential, default) — photos play in the stored/album order and keep refreshing as before.
- **Losowy** (shuffle) — each pass is reshuffled without duplicates by stable photo ID. With two or more photos, the first photo of a new pass is never the same as the last photo of the previous pass.

The setting is available from the main **Ustawienia → Opcje pokazu** menu (also usable by local-only users without a gateway) and from the Home Assistant panel **Opcje pokazu**. The setting is local only and is never sent to the gateway or included in remotely signed settings. After an update the default order remains sequential.

Shuffle works for local photos (DCIM/ZOOM.ME and Pictures/ZoomMe), for the gateway album, and offline from the cached preview files. Previous/Next scroll through the current pass and reuse its position; auto-advance uses the same forward step. Manual rewind may show a previously seen photo. While the list changes, the displayed photo is kept until the next step, deleted IDs are skipped and newly discovered IDs are appended to the end of the current pass. A successful refresh of an empty album is distinguished from a network/parse error, and playback continues from the available cache after losing Wi-Fi. The frame reports images it cannot open and skips them while continuing the slideshow.

With uploads enabled, an Immich outage can still return a complete catalog using the last matching album list and current uploads. This is different from losing frame Wi-Fi, when only previously cached files can play. A published upload does not confirm that the frame has shown or cached it. If the panel loses a write response, check the current library before retrying.

## Home Assistant dashboard

Create an editable dashboard in Home Assistant and connect it through the gateway. Use standard Tile, History graph, Grid, and Button cards. The frame reads the dashboard and current values when you open the panel. Tap a temperature or humidity reading for a full-screen 24-hour chart, then use **Wróć do widoku** to return to the same tab. Light buttons show the state reported by Home Assistant after a tap, with the label and icon controlled by the dashboard.

See [dashboard setup and supported cards](docs/gateway.md#use-a-dashboard-view-as-the-panel).

## What was tested

A ZM7WIFI ran the Immich slideshow, crop modes, sensor panel, scheduled screen sleep and wake, and a signed app update delivered over Wi-Fi. The slideshow also advanced after restarting the launcher with Wi-Fi disabled. The native dashboard was also tested through the permanent gateway on ZM7WIFI, including temperature and humidity charts, tab navigation, light state confirmation, and dashboard edits with the same installed APK. A full power-loss startup remains unverified because the reference frame stayed running on its battery when its cables were disconnected.

Run the gateway tests with Pillow installed (`python3-pil` on Debian):

```sh
python3 -m unittest discover -s gateway/tests -v
```

Run the deterministic slide-queue tests on a stock JDK (no Gradle, no dependency downloads):

```sh
javac app/launcher/src/main/java/io/kadius/zoomme/launcher/SlideQueue.java \
      app/launcher/src/test/java/io/kadius/zoomme/launcher/SlideQueueTest.java -d /tmp/sq-classes
java -cp /tmp/sq-classes io.kadius.zoomme.launcher.SlideQueueTest
```
