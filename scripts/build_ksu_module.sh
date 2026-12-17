#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
KSU_DIR="$ROOT/ksu_module"
DIST_DIR="$ROOT/dist"
BUILD_DIR="$ROOT/build/dex"
VERSION="$(grep '^version=' "$KSU_DIR/module.prop" | cut -d= -f2)"
ZIP_PATH="$DIST_DIR/q25-touch-calibration-${VERSION}.zip"

find_d8() {
    if command -v d8 >/dev/null 2>&1; then
        command -v d8
        return 0
    fi
    for sdk in "${ANDROID_HOME:-}" "${ANDROID_SDK_ROOT:-}" "$HOME/Android/Sdk"; do
        [ -n "$sdk" ] && [ -d "$sdk/build-tools" ] || continue
        local found
        found="$(find "$sdk/build-tools" -maxdepth 2 -name d8 -type f 2>/dev/null | sort -V | tail -n 1 || true)"
        if [ -n "$found" ]; then
            echo "$found"
            return 0
        fi
    done
    return 1
}

D8="$(find_d8)" || {
    echo "ERROR: Android SDK 'd8' not found. Set ANDROID_HOME or ANDROID_SDK_ROOT." >&2
    exit 1
}

rm -rf "$BUILD_DIR"
mkdir -p "$BUILD_DIR/classes" "$DIST_DIR"

echo "Using d8: $D8"
javac --release 11 -d "$BUILD_DIR/classes" "$KSU_DIR/src/TouchCalCli.java"
"$D8" --min-api 28 --output "$BUILD_DIR" "$BUILD_DIR/classes/"*.class
cp "$BUILD_DIR/classes.dex" "$KSU_DIR/touch_cal_cli.dex"

rm -f "$ZIP_PATH"
(
    cd "$KSU_DIR"
    zip -9 -X "$ZIP_PATH" \
        module.prop \
        customize.sh \
        common.sh \
        service.sh \
        action.sh \
        uninstall.sh \
        calibration.conf \
        touch_cal_cli.dex
)

SHA256="$(sha256sum "$ZIP_PATH" | awk '{print $1}')"
SIZE="$(wc -c < "$ZIP_PATH")"
echo "Built $ZIP_PATH ($SIZE bytes)"
echo "SHA-256: $SHA256"
