#!/usr/bin/env bash
# setup_android.sh — download a JDK 17 and the Android SDK build-tools + platform
# into ./jdk and ./android-sdk, so the agent can build APKs with no Android Studio.
#
#   bash setup_android.sh
#
# Then export the two variables it prints (add them to ~/.bashrc to keep them).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
JDK_DIR="$ROOT/jdk"
SDK_DIR="$ROOT/android-sdk"
BT_VERSION="34.0.0"
PLATFORM="android-36"

OS="$(uname -s)"
ARCH="$(uname -m)"
case "$OS" in
  Linux)
    BT_FILE="build-tools_r34-linux.zip"
    JDK_OS="linux"
    ;;
  Darwin)
    BT_FILE="build-tools_r34-macosx.zip"
    JDK_OS="mac"
    ;;
  *)
    echo "Unsupported OS: $OS — install Android Studio's SDK and a JDK 17, then set ANDROID_SDK_ROOT and JAVA_HOME." >&2
    exit 1
    ;;
esac
case "$ARCH" in
  aarch64|arm64) JDK_ARCH="aarch64" ;;
  *)             JDK_ARCH="x64" ;;
esac

JDK_URL="${JDK_URL:-https://api.adoptium.net/v3/binary/latest/17/ga/${JDK_OS}/${JDK_ARCH}/jdk/hotspot/normal/eclipse}"
BT_URL="${BT_URL:-https://dl.google.com/android/repository/${BT_FILE}}"
PLAT_URL="${PLAT_URL:-https://dl.google.com/android/repository/platform-36_r02.zip}"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

fetch() {  # fetch <url> <dest>
  echo "-> $2"
  curl -fsSL --retry 3 -o "$2" "$1" || { echo "download failed: $1" >&2; exit 1; }
}

echo "== JDK 17 =="
if [ -x "$JDK_DIR/bin/java" ]; then
  echo "   already at $JDK_DIR"
else
  fetch "$JDK_URL" "$TMP/jdk.tar.gz"
  mkdir -p "$JDK_DIR"
  tar xzf "$TMP/jdk.tar.gz" -C "$JDK_DIR" --strip-components=1
fi

echo "== Android SDK =="
if [ -f "$SDK_DIR/platforms/$PLATFORM/android.jar" ] && [ -x "$SDK_DIR/build-tools/$BT_VERSION/aapt2" ]; then
  echo "   already at $SDK_DIR"
else
  fetch "$BT_URL" "$TMP/build-tools.zip"
  fetch "$PLAT_URL" "$TMP/platform.zip"
  mkdir -p "$SDK_DIR/build-tools" "$SDK_DIR/platforms"
  rm -rf "$SDK_DIR/build-tools/$BT_VERSION" "$SDK_DIR/platforms/$PLATFORM"
  unzip -q "$TMP/build-tools.zip" -d "$TMP/bt"
  unzip -q "$TMP/platform.zip" -d "$TMP/plat"
  mv "$(find "$TMP/bt" -maxdepth 1 -mindepth 1 -type d | head -1)" "$SDK_DIR/build-tools/$BT_VERSION"
  mv "$(find "$TMP/plat" -maxdepth 1 -mindepth 1 -type d | head -1)" "$SDK_DIR/platforms/$PLATFORM"
fi

cat <<EOF

Done. Add these to your shell (or ~/.bashrc):

  export ANDROID_SDK_ROOT="$SDK_DIR"
  export JAVA_HOME="$JDK_DIR"
  export PATH="\$JAVA_HOME/bin:\$PATH"

Check it with:

  python -c "import android_build; print(android_build.doctor())"
EOF
