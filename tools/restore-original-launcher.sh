#!/bin/bash
# Explicit rollback: removes our launcher and starts the original system app.
set -euo pipefail
source "$(dirname "$0")/android-env.sh"
[[ $(adb shell getprop ro.build.display.id | tr -d '\r') == ZM7WIFI_20150717 ]] || { echo 'Unexpected device' >&2; exit 1; }
adb shell pm path me.zoom.receiver | grep -q '^package:' || { echo 'Original launcher not found' >&2; exit 1; }
if adb shell pm path io.kadius.zoomme.launcher | grep -q '^package:'; then adb uninstall io.kadius.zoomme.launcher; fi
adb shell am start -W -n me.zoom.receiver/.activities.LauncherActivity
