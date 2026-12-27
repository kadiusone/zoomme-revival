#!/bin/bash
set -euo pipefail
source "$(dirname "$0")/android-env.sh"
cd "$PROJECT_ROOT"
[[ $(adb shell getprop ro.build.display.id | tr -d '\r') == ZM7WIFI_20150717 ]] || { echo 'Unexpected device' >&2; exit 1; }
./tools/build-launcher.sh
adb install --no-streaming -r app/build/launcher/zoomme-launcher.apk
adb shell am start -W -n io.kadius.zoomme.launcher/.MainActivity
