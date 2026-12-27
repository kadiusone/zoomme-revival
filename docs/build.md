# Build and install

Use JDK 17, Android SDK Platform 33, Build Tools 33.0.2 and Platform Tools. Set `JAVA_HOME` and `ANDROID_HOME` if the tooling is installed outside the defaults used in `tools/android-env.sh`. Optional remote management also needs OpenSSL. Enable USB debugging on the frame and make sure `adb devices` lists the intended device.

For OTA and signed configuration, [generate a management key](remote-management.md#prepare-a-build) before the first build.

```sh
./tools/build-launcher.sh
./tools/deploy-launcher.sh
```

The build produces `app/build/launcher/zoomme-launcher.apk` with a v1 signature for Android 4.2. Use the same local `.toolchain/debug.keystore` for later builds so Android can install them over the existing app. The first build generates this key locally. A new clone generates a different key unless you provide your own original keystore.

Press Android Home, then choose **Zoom.me Revival → Always** if asked to pick a launcher. The app menu can open the original launcher and Android Settings. To remove an installation, use Android's app settings. Removing the app deletes its local settings and photo cache.

## Tests

Run the gateway tests:

```sh
python3 -m unittest discover -s gateway/tests -v
```

Run the deterministic slide-queue tests on a stock JDK (no Gradle, no dependency downloads):

```sh
javac app/launcher/src/main/java/io/kadius/zoomme/launcher/SlideQueue.java \
      app/launcher/src/test/java/io/kadius/zoomme/launcher/SlideQueueTest.java -d /tmp/sq-classes
java -cp /tmp/sq-classes io.kadius.zoomme.launcher.SlideQueueTest
```

On the frame, **Immich** opens the album setup. **Harmonogram** opens the screen schedule and **Opcje pokazu** exposes slideshow controls. After installing a new APK, Android may ask again which Home app to use.

## Manual device scenario (not executed)

Use local photos for steps 1–4 and a gateway album for steps 5–6.

1. Open the launcher, choose **Zdjęcia** to start a local slideshow from DCIM/ZOOM.ME or Pictures/ZoomMe.
2. Open **Ustawienia → Opcje pokazu** (also reachable from the Home Assistant panel) and switch between **Sekwencyjnie** and **Losowy**.
3. With **Losowy** and at least 4 photos, walk one full pass; it must cover every available photo once before a new pass starts. Restart the launcher and confirm that the ordering preference is still set to **Losowy**.
4. At a pass boundary, **Poprzednie** returns to the actual last photo of the previous pass, and **Następne** returns to the first photo of the new pass without re-shuffling.
5. Remove the currently shown photo and its successor from the album; playback continues at the next surviving photo instead of rewinding.
6. With Wi-Fi down, the frame continues from the cached preview; an empty album reports "Album jest pusty." (gateway reachable) or "Brak połączenia z gateway i pusty cache." (offline).

This scenario has **not been executed** on a device in this session; only JVM, gateway and API 17 build verification were performed.
