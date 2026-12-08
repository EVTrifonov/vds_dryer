#!/bin/sh

MODULE="vds_dryer.py"

for KLIPPER_DIR in \
    "/usr/data/zmod/klipper" \
    "/usr/prog/klipper"; do
    EXTRAS="$KLIPPER_DIR/klippy/extras"
    if [ -L "$EXTRAS/$MODULE" ] || [ -f "$EXTRAS/$MODULE" ]; then
        rm -f "$EXTRAS/$MODULE"
        echo "VDS Dryer: removed -> $EXTRAS/$MODULE"
    fi

    EXCLUDE="$KLIPPER_DIR/.git/info/exclude"
    if [ -f "$EXCLUDE" ]; then
        sed -i "/klippy\/extras\/$MODULE/d" "$EXCLUDE"
    fi
done

echo "VDS Dryer plugin uninstalled"
echo "REBOOT" >/tmp/printer