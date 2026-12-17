#!/system/bin/sh
# Shared helpers for q25_touch_calibration KernelSU / Magisk module.
# Expects MODDIR to point to the module directory containing touch_cal_cli.dex & calibration.conf.

find_s2716b_descriptor() {
    dumpsys input 2>/dev/null | awk '
        /Event Hub State:/ { in_eh=1; next }
        /Input Reader State/ { exit }
        in_eh && /^[[:space:]]*[0-9]+:[[:space:]]+s2716b_ts([[:space:]]|$)/ { in_dev=1; next }
        in_eh && /^[[:space:]]*[0-9]+:[[:space:]]+/ { in_dev=0 }
        in_eh && in_dev && /Descriptor:/ {
            sub(/^.*Descriptor:[[:space:]]*/, "", $0)
            gsub(/[[:space:]]+/, "", $0)
            print $0
            exit
        }
    '
}

resolve_set_tx() {
    CLASSPATH="$MODDIR/touch_cal_cli.dex" app_process /system/bin TouchCalCli tx-set 2>/dev/null
}

float_bits() {
    CLASSPATH="$MODDIR/touch_cal_cli.dex" app_process /system/bin TouchCalCli bits "$@" 2>/dev/null
}

apply_affine() {
    if [ "$#" -ne 6 ]; then
        return 1
    fi
    DESC=$(find_s2716b_descriptor)
    [ -n "$DESC" ] || return 1
    TX=$(resolve_set_tx)
    [ -n "$TX" ] || return 1
    BITS=$(float_bits "$1" "$2" "$3" "$4" "$5" "$6")
    [ -n "$BITS" ] || return 1
    set -- $BITS
    [ "$#" -eq 6 ] || return 1

    for ROT in 0 1 2 3; do
        OUT=$(service call input "$TX" s16 "$DESC" i32 "$ROT" i32 1 \
            i32 "$1" i32 "$2" i32 "$3" i32 "$4" i32 "$5" i32 "$6" 2>&1)
        RC=$?
        [ "$RC" -eq 0 ] || return 1
        case "$OUT" in
            *Exception*|*exception*|*Error*|*error*) return 1 ;;
        esac
    done
    return 0
}

apply_from_conf() {
    [ -f "$MODDIR/calibration.conf" ] || return 1
    # shellcheck source=/dev/null
    . "$MODDIR/calibration.conf"
    apply_affine "$X_SCALE" "$X_YMIX" "$X_OFFSET" "$Y_XMIX" "$Y_SCALE" "$Y_OFFSET"
}

reset_identity() {
    apply_affine 1.0 0.0 0.0 0.0 1.0 0.0
}

get_live_affine_block() {
    dumpsys input 2>/dev/null | awk '
        /Input Reader State/ { in_ir=1; next }
        /UnwantedInteractionBlocker:/ || /Input Dispatcher State:/ { exit }
        in_ir && /Device [0-9]+: s2716b_ts/ { in_dev=1; next }
        in_ir && /Device [0-9]+:/ { in_dev=0 }
        in_ir && in_dev && /Affine Transformation:/ { in_aff=1; next }
        in_ir && in_dev && in_aff && /Viewport / { exit }
        in_ir && in_dev && in_aff { print }
    '
}

is_calibrated() {
    BLOCK=$(get_live_affine_block)
    [ -n "$BLOCK" ] || return 1
    XO=$(printf '%s\n' "$BLOCK" | awk '/X offset:/ { print $NF; exit }')
    YO=$(printf '%s\n' "$BLOCK" | awk '/Y offset:/ { print $NF; exit }')
    [ -n "$XO" ] && [ -n "$YO" ] || return 1
    if [ "$XO" = "0.000" ] && [ "$YO" = "0.000" ]; then
        return 1
    fi
    return 0
}
