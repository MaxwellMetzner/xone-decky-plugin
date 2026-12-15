#!/bin/bash
set -eu
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
exec /usr/bin/python3 -I -B "$(dirname -- "$0")/xone_maintenance.py" uninstall
