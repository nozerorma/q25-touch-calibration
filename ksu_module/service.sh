#!/system/bin/sh
MODDIR="${0%/*}"
. "$MODDIR/common.sh"

# Wait up to 60s for Android boot and s2716b_ts input registration
i=0
while [ "$i" -lt 60 ]; do
    if [ "$(getprop sys.boot_completed)" = "1" ] && [ -n "$(find_s2716b_descriptor)" ]; then
        break
    fi
    sleep 1
    i=$((i + 1))
done

[ -n "$(find_s2716b_descriptor)" ] || exit 0

if ! is_calibrated; then
    apply_from_conf
fi
