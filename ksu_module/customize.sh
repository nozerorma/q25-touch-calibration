#!/system/bin/sh
HW=$(getprop ro.hardware)
DEV=$(getprop ro.product.device)
BOARD=$(getprop ro.board.platform)
ui_print "- Device: $DEV (hardware=$HW, platform=$BOARD)"
case "$HW:$BOARD:$DEV" in
    *mt6789*|*Q25*|*q25*) ;;
    *) abort "! Unsupported device ($DEV / $HW / $BOARD). Expected Zinwa Q25 / mt6789." ;;
esac

OLD_CONF="/data/adb/modules/q25_touch_calibration/calibration.conf"
if [ -f "$OLD_CONF" ]; then
    ui_print "- Preserving existing calibration.conf from previous install"
    cp "$OLD_CONF" "$MODPATH/calibration.conf" || abort "! Failed to preserve calibration.conf"
fi

set_perm "$MODPATH/common.sh" 0 0 0755
set_perm "$MODPATH/service.sh" 0 0 0755
set_perm "$MODPATH/action.sh" 0 0 0755
set_perm "$MODPATH/uninstall.sh" 0 0 0755
set_perm "$MODPATH/touch_cal_cli.dex" 0 0 0644
set_perm "$MODPATH/calibration.conf" 0 0 0644

MODDIR="$MODPATH"
. "$MODPATH/common.sh"

if [ "$(getprop sys.boot_completed)" = "1" ] && apply_from_conf; then
    ui_print "- Applied Q25 touch calibration live (no reboot needed)!"
    get_live_affine_block | while IFS= read -r line; do
        ui_print "  $line"
    done
else
    ui_print "- Installed! Calibration will apply automatically at boot via service.sh."
fi
