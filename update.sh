#!/bin/sh

PLUGIN_DIR="$(cd "$(dirname "$0")" && pwd)"
MODULE="vds_dryer.py"
TARGET_FILE="$PLUGIN_DIR/$MODULE"

if [ ! -f "$TARGET_FILE" ] && [ -f "/usr/data/.mod/.zmod$TARGET_FILE" ]; then
    TARGET_FILE="/usr/data/.mod/.zmod$TARGET_FILE"
fi

for KLIPPER_DIR in \
    "/usr/data/zmod/klipper" \
    "/usr/prog/klipper"; do
    EXTRAS="$KLIPPER_DIR/klippy/extras"
    if [ -d "$EXTRAS" ]; then
        LINK_SRC="$TARGET_FILE"
        if [ -d "/usr/data/.mod/.zmod" ] && [ -f "/usr/data/.mod/.zmod$PLUGIN_DIR/$MODULE" ]; then
            LINK_SRC="/usr/data/.mod/.zmod$PLUGIN_DIR/$MODULE"
        fi

        ln -sf "$LINK_SRC" "$EXTRAS/$MODULE"
        echo "VDS Dryer: symlink -> $EXTRAS/$MODULE -> $LINK_SRC"

        EXCLUDE="$KLIPPER_DIR/.git/info/exclude"
        if [ -f "$EXCLUDE" ] && ! grep -q "klippy/extras/$MODULE" "$EXCLUDE"; then
            echo "klippy/extras/$MODULE" >> "$EXCLUDE"
            echo "VDS Dryer: added to $EXCLUDE"
        fi
    fi
done

echo "VDS Dryer: setup complete"
echo "REBOOT" >/tmp/printer