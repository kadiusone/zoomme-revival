#!/bin/bash
# Source this file: source tools/android-env.sh
PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export ANDROID_HOME="${ANDROID_HOME:-$HOME/Library/Android/sdk}"
export ANDROID_SDK_ROOT="$ANDROID_HOME"
if [[ -z "${JAVA_HOME:-}" ]]; then
  if [[ -x "$PROJECT_ROOT/.toolchain/jdk17/Contents/Home/bin/javac" ]]; then
    JAVA_HOME="$PROJECT_ROOT/.toolchain/jdk17/Contents/Home"
  elif [[ -x /usr/libexec/java_home ]]; then
    JAVA_HOME=$(/usr/libexec/java_home -v 17)
  else
    JAVA_HOME="$(dirname "$(dirname "$(readlink -f "$(command -v javac)")")")"
  fi
fi
export JAVA_HOME
export BUILD_TOOLS="$ANDROID_HOME/build-tools/33.0.2"
export ANDROID_JAR="$ANDROID_HOME/platforms/android-33/android.jar"
export PATH="$JAVA_HOME/bin:$BUILD_TOOLS:$PATH"
if ! command -v adb >/dev/null 2>&1; then
  export PATH="$ANDROID_HOME/platform-tools:$PATH"
fi
