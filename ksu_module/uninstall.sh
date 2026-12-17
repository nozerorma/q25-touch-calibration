#!/system/bin/sh
MODDIR="${0%/*}"
if [ -f "$MODDIR/common.sh" ]; then
    . "$MODDIR/common.sh"
    reset_identity >/dev/null 2>&1 || true
fi
