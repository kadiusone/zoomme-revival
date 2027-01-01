#!/bin/bash
set -euo pipefail
source "$(dirname "$0")/android-env.sh"
cd "$PROJECT_ROOT"
OUT="$PROJECT_ROOT/app/build/launcher"
umask 077
mkdir -p "$OUT/classes" "$OUT/dex" "$OUT/generated" "$PROJECT_ROOT/.toolchain"
MANAGEMENT_KEY="$PROJECT_ROOT/.toolchain/management-private.pem"
PUBLIC_KEY=""
if [[ -f "$MANAGEMENT_KEY" ]]; then
  PUBLIC_KEY=$(openssl pkey -in "$MANAGEMENT_KEY" -pubout -outform DER | openssl base64 -A)
fi
cat > "$OUT/generated/ManagementTrust.java" <<EOF
package io.kadius.zoomme.launcher;
final class ManagementTrust {
    static final String PUBLIC_KEY = "$PUBLIC_KEY";
}
EOF
for path in "$JAVA_HOME/bin/javac" "$JAVA_HOME/bin/keytool" "$BUILD_TOOLS/aapt" "$BUILD_TOOLS/d8" "$BUILD_TOOLS/apksigner" "$BUILD_TOOLS/zipalign"; do
  [[ -x "$path" ]] || { echo "Missing tool: $path" >&2; exit 1; }
done
[[ -f "$ANDROID_JAR" ]] || { echo "Missing Android SDK platform 33" >&2; exit 1; }
"$JAVA_HOME/bin/javac" --release 8 -classpath "$ANDROID_JAR" -d "$OUT/classes" app/launcher/src/main/java/io/kadius/zoomme/launcher/*.java "$OUT/generated/ManagementTrust.java"
"$JAVA_HOME/bin/jar" cf "$OUT/classes.jar" -C "$OUT/classes" .
"$BUILD_TOOLS/d8" --min-api 17 --lib "$ANDROID_JAR" --output "$OUT/dex" "$OUT/classes.jar"
rm -f "$OUT/unsigned.apk" "$OUT/aligned.apk" "$OUT/zoomme-launcher.apk" "$OUT/zoomme-launcher.apk.idsig"
"$BUILD_TOOLS/aapt" package -f -M app/launcher/src/main/AndroidManifest.xml -A app/launcher/src/main/assets -I "$ANDROID_JAR" -F "$OUT/unsigned.apk"
(cd "$OUT/dex" && "$BUILD_TOOLS/aapt" add "$OUT/unsigned.apk" classes.dex)
"$BUILD_TOOLS/zipalign" -f 4 "$OUT/unsigned.apk" "$OUT/aligned.apk"
KEYSTORE="$PROJECT_ROOT/.toolchain/debug.keystore"
if [[ ! -f "$KEYSTORE" ]]; then
  "$JAVA_HOME/bin/keytool" -genkeypair -keystore "$KEYSTORE" -storepass android -keypass android -alias androiddebugkey -keyalg RSA -keysize 2048 -validity 10000 -dname 'CN=Zoom.me Revival local build' -storetype JKS
fi
"$BUILD_TOOLS/apksigner" sign --ks "$KEYSTORE" --ks-key-alias androiddebugkey --ks-pass pass:android --key-pass pass:android --min-sdk-version 17 --v1-signing-enabled true --v2-signing-enabled true --out "$OUT/zoomme-launcher.apk" "$OUT/aligned.apk"
"$BUILD_TOOLS/apksigner" verify --verbose --min-sdk-version 17 "$OUT/zoomme-launcher.apk"
"$BUILD_TOOLS/aapt" dump badging "$OUT/zoomme-launcher.apk" | grep -E '^(package:|sdkVersion:|targetSdkVersion:|launchable-activity:)'
echo "Built: $OUT/zoomme-launcher.apk"
