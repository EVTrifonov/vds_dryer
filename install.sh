#!/bin/sh

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
sh "$SCRIPT_DIR/update.sh"

echo "VDS Dryer plugin installed"
echo "REBOOT" >/tmp/printer