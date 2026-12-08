#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# meshbox-wifi-set.sh — SSH-only helper: connect a MeshCom ESP32 to a WLAN (F49).
#
#   meshbox-wifi-set.sh /dev/ttyUSB1 "SSID" [--from-nm "<nm-connection>"]
#
# The password NEVER travels as an argument (shell history, ps, /proc/<pid>/cmdline,
# journals): it is either asked interactively without echo (read -rs) or read from
# the existing NetworkManager profile (--from-nm, needs root — the NM keyfiles in
# /etc/NetworkManager/system-connections are the ONLY place a PSK lives on this
# box). The password reaches the device exactly once, over the serial line, via
# stdin of the embedded python — never via argv or environment.
#
# This script is the ONLY way from a shell to --setssid/--setpwd, and it is only
# ever reachable over SSH by the operator. The browser path (engine, loopback
# service, proxy routes) has no write access toward the radio at all: tests/
# test-f49.py greps engine and web artifacts for the forbidden words (the F37
# poweroff approach). Transaction inside the port's flock window (engine
# pattern): --setssid <ssid> -> --setpwd (stdin) -> --save -> verify via
# --wifistat. Logged: port, SSID, result, IP — never the password.
set -euo pipefail

usage() {
    echo "usage: $0 <tty /dev/ttyUSB<n>|/dev/ttyACM<n>> <ssid> [--from-nm <nm-connection>]" >&2
    echo "the password is asked (no echo) or taken from the NM profile — never an argument" >&2
    exit 2
}

[ $# -ge 2 ] || usage
TTY=$1; SSID=$2; shift 2
FROM_NM=""
while [ $# -gt 0 ]; do
    case "$1" in
        --from-nm)
            FROM_NM=${2:-}; [ -n "$FROM_NM" ] || usage; shift 2;;
        *)
            # any further positional argument would be a place where a password
            # could stand — refuse by design (usage, not interpretation)
            usage;;
    esac
done
case "$TTY" in
    /dev/ttyUSB[0-9]*|/dev/ttyACM[0-9]*) ;;
    *) usage;;
esac
[ -e "$TTY" ] || { echo "no such device: $TTY" >&2; exit 1; }

PY=${MESHBOX_WIFI_SET_PY:-}
if [ -z "$PY" ]; then
    PY=/opt/venvs/meshcore-venv/bin/python     # raspi-mesh: engine venv has pyserial
    [ -x "$PY" ] || PY=$(command -v python3)
fi

if [ -n "$FROM_NM" ]; then
    PSK=$(nmcli -s -g 802-11-wireless-security.psk secret get "$FROM_NM" 2>/dev/null || true)
    [ -n "$PSK" ] || { echo "--from-nm: no PSK in profile \"$FROM_NM\" (root? name exact?)" >&2; exit 1; }
else
    read -rs -p "WLAN password for \"$SSID\" (typed blind): " PSK
    echo >&2
fi
[ -n "$PSK" ] || { echo "empty password — aborted" >&2; exit 1; }

LOCK="/var/lock/meshcore-$(basename "$TTY").lock"
exec 9>"$LOCK"
flock -n 9 || { echo "$TTY busy (cron minute or an interactive session) — try again" >&2; exit 1; }

HELPER=$(mktemp /tmp/meshbox-wifi-set.XXXXXX.py)
trap 'rm -f "$HELPER"' EXIT
cat >"$HELPER" <<'PYEOF'
import sys, time
import serial                                  # pyserial (engine venv or python3-serial)

tty, ssid = sys.argv[1], sys.argv[2]
psk = sys.stdin.readline().rstrip("\r\n")      # stdin: the password's only path


def cmd(ser, text, wait=1.2):
    ser.write((text + "\r").encode("ascii", "ignore"))
    end = time.time() + wait
    out = b""
    while time.time() < end:
        out += ser.read(max(ser.in_waiting, 1))
        time.sleep(0.05)
    return out.decode("utf-8", "ignore")


try:
    ser = serial.Serial(tty, 115200, timeout=1)
except OSError as e:
    print(f"serial open failed: {e}")
    sys.exit(1)
try:
    cmd(ser, "", 0.6)                          # wake console (engine pattern)
    cmd(ser, "--setssid " + ssid)
    cmd(ser, "--setpwd " + psk)                # to the CHIP only — never echoed on
    cmd(ser, "--save", 2.0)                    # into flash: the device is the vault
    stat = ip = rssi = ""
    for _ in range(10):                        # --save reconnects; give it time
        time.sleep(2)
        w = cmd(ser, "--wifistat", 2.0)
        for line in w.splitlines():
            if "[WIFI]" not in line:
                continue
            t = line.split(";")
            if "stat" in t and "up" in t[t.index("stat") + 1:t.index("stat") + 2]:
                stat = "up"
            for k, key in (("rssi", "rssi"), ("localip", "ip")):
                if k in t:
                    v = t[t.index(k) + 1:t.index(k) + 2]
                    if v:
                        if key == "rssi":
                            rssi = v[0]
                        else:
                            ip = v[0]
        if stat == "up" and ip:
            break
    print(f"port={tty} ssid={ssid} stat={stat or 'unknown'} ip={ip or '-'} rssi={rssi or '-'}")
    sys.exit(0 if stat == "up" else 1)
finally:
    ser.close()
PYEOF

# stdout of the python is operator information (no password by construction);
# `logger` puts the same line into the journal — grep-able, secret-free.
RESULT=$(printf '%s\n' "$PSK" | "$PY" "$HELPER" "$TTY" "$SSID") || RC=$?
RC=${RC:-0}
unset PSK
echo "$RESULT"
command -v logger >/dev/null && logger -t meshbox-wifi-set \
    "port=$TTY ssid=$SSID rc=$RC (password never logged)"
exit "$RC"
