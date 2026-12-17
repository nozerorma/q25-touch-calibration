#!/system/bin/sh
MODDIR="${0%/*}"
. "$MODDIR/common.sh"

if is_calibrated; then
    if reset_identity; then
        echo "Calibration disabled (identity restored)"
    else
        echo "Failed to restore identity calibration"
        exit 1
    fi
else
    if apply_from_conf; then
        echo "Calibration applied live"
    else
        echo "Failed to apply calibration"
        exit 1
    fi
fi

get_live_affine_block
