#!/usr/bin/env bash
# Run on the Deck over an authenticated SSH connection. All probes are read-only.
set -u
export LC_ALL=C
probe() {
  printf '\n[%s]\n' "$1"
  shift
  "$@"
  local result=$?
  if (( result != 0 )); then printf 'unavailable (exit %s)\n' "$result"; fi
}

name='Xone Driver Manager'
homebrew="$HOME/homebrew"
probe timestamp date -u +%FT%TZ
probe system grep -E '^(ID|VERSION_ID|BUILD_ID|STEAMOS_DEFAULT_UPDATE_BRANCH)=' /etc/os-release
probe kernel uname -r
probe boot cat /proc/sys/kernel/random/boot_id /proc/uptime
probe protection steamos-readonly status
probe loader cat "$homebrew/services/.loader.version"
probe service systemctl show plugin_loader.service -p ActiveState -p SubState
probe plugin python3 -c 'import json,sys; p=json.load(open(sys.argv[1])); print(p["name"],p["version"])' "$homebrew/plugins/$name/plugin.json"
probe dkms dkms status
probe modules grep -E '^(xone|xpad_noone)' /proc/modules
for mod in xone_dongle xone_gip xone_gip_gamepad xpad_noone; do
  probe "$mod" modinfo -F srcversion "$mod"
done
shopt -s nullglob
for param in /sys/module/{xone*,xpad_noone}/parameters/*; do probe "$param" cat "$param"; done
probe firmware find /usr/lib/firmware -maxdepth 3 '(' -iname '*xow*' -o -iname '*xone*' -o -iname '*mt76*' ')'
probe usb lsusb -t
for vendor in /sys/bus/usb/devices/*/idVendor; do
  dev=${vendor%/idVendor}
  [[ $(<"$vendor") == 045e ]] || continue
  case $(<"$dev/idProduct") in 02e6|02fe|02f9|091e) ;; *) continue ;; esac
  for f in idVendor idProduct busnum devnum power/control power/runtime_status; do probe "$dev/$f" cat "$dev/$f"; done
  for binding in "$dev":*/driver; do probe interface readlink -f "$binding"; done
done
printf '\n[gip and input devices]\n'
for d in /sys/bus/gip/devices/*; do
  printf '%s\n' "${d##*/}"
  readlink "$d/driver" || true
  find -L "$d" -maxdepth 4 -name 'event[0-9]*' -printf '%f\n'
done
if [[ -n ${SSH_CONNECTION:-} ]]; then
  iface=$(ip route get "${SSH_CONNECTION%% *}" | awk '{for(i=1;i<NF;i++) if ($i=="dev"){print $(i+1); exit}}')
  printf '\n[SSH interface]\n%s\n' "$iface"
  probe interface_path readlink -f "/sys/class/net/$iface/device"
fi
probe kernel_log journalctl -k -b -n 40 --no-pager --output=short-monotonic --grep='(?i)xone|xpad.noone|xow_dongle|gip[0-9]'
probe loader_log journalctl -u plugin_loader.service -b -n 25 --no-pager --output=short-monotonic --grep='(?i)xone'
logs=("$homebrew/logs/$name/"*.log)
if (( ${#logs[@]} )); then
  printf '\n[recent plugin messages]\n'
  tail -n 60 "${logs[-1]}" | grep -Ei 'kernel|driver|adapter|firmware|error|plugin' | tail -20
fi
exit 0
