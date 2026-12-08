#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""F49 regression suite — Radio devices (ESP32) on the page + on-demand WLAN scan.

The engine queries `--wifistat` on MeshCom ports (read-only, inside the flock
window) and renders every radio chip; the SSID list comes from the Pi via a
marker the /wlan-scan button queues (F24 pattern, service-side 60 s cooldown).
Connecting a chip to a WLAN is SSH-only (meshbox-wifi-set.sh) — the whole point
of this suite is proving the browser path cannot do it.

  t0   all F49 artifacts exist
  t1   --wifistat up: both lines merged (stat/rssi/ssid/localip/chan)
  t2   --wifistat down: state only, NO invented SSID; junk self-heals
  t3   junk / no [WIFI] line -> None (renders "unknown", never a guess)
  t4   probe wiring: engine queries --wifistat (and only that)
  t5   rendering: up green / down red / meshcore "kein WLAN (Repeater-FW)",
       sorted by station, dashes for what the chip did not report
  t6   find_wifi_iface: phy80211 + operstate up (cfg80211 reality on both Pis)
  t7   scan marker: consumed exactly once (F24 discipline)
  t8   run_wlan_scan: stub nmcli -> dedup strongest BSS per SSID, junk lines
       skipped, errors recorded, state atomic with scanned_utc
  t9   scan block rendering: no iface = honest line, no scan yet, age of facts
  t10  wlan-dev cron tag: only on state change (flap visible, steady quiet)
  t11  safety: engine + web artifacts carry no setssid/setpwd/wifiset word;
       the SSH helper takes no password argument (usage refusal)
  t12  helper core: password via stdin only, serial sequence setssid/setpwd/
       save/wifistat, output free of the password
  t13  service live: POST /wlan-scan queues, re-press = queued, after consume
       = 429 cooldown, unknown POST path still 404
  t14  version 1.49.0 and FEATURES.md documents F49

Run:  python3 test-f49.py [engine-path]
"""
import importlib.util
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
ENGINE = sys.argv[1] if len(sys.argv) > 1 else os.path.join(REPO, "mesh-neighbors.py")
FEATURES = os.path.join(REPO, "FEATURES.md")
SVC = os.path.join(REPO, "mesh-time-sync.py")

PASS = []


def check(name, ok, detail=""):
    if ok:
        PASS.append(name)
        print(f"PASS {name}")
    else:
        print(f"FAIL {name} :: {detail}")
        sys.exit(1)


def artifact(name):
    path = os.path.join(REPO, "deploy", name)
    if not os.path.exists(path):
        return None, ""
    return path, open(path, encoding="utf-8").read()


def code_only(text):
    lines = []
    for ln in text.splitlines():
        ln = ln.split("#", 1)[0]
        if not ln.lstrip().startswith("#"):
            lines.append(ln)
    return "\n".join(lines)


spec = importlib.util.spec_from_file_location("mn", ENGINE)
mn = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mn)

WS, WS_TXT = artifact("meshbox-wifi-set.sh")
NGINX, NGINX_TXT = artifact("nginx-sites-enabled-default.conf")
LIGHTY, LIGHTY_TXT = artifact("lighttpd-mesh-dashboard.conf")
check("t0 all F49 artifacts exist",
      all(p for p in (WS, NGINX, LIGHTY)) and os.path.isfile(SVC),
      str([WS, NGINX, LIGHTY, SVC]))

# ------------------------------------------------ t1/t2/t3 --wifistat parsing
# Shape measured on the live chip 2026-12-08: three ;-lines, the detail line NOT
# pair-aligned. Fixture uses a made-up SSID and an RFC-5737 address (public repo).
UP_REPLY = (
    "--wifistat\r\n"
    "[WIFI];stat;up;rssi;-53;bssid;02:11:22:33:44:55;chan;5;age_s;159837;"
    "got_ip_n;1;ip;1;ms;159844191\n"
    "[WIFI];stat;ssid;NET-A;localip;198.51.100.77;hostip;203.0.113.9;iWlanWait;0;"
    "wd_stage;0;policy;1;scan_pending;0;bringups;1;bringup_ms;2623;last_got_ip_ms;7022;"
    "last_disc_ms;0\n"
    "[WIFI];link;up;rssi;-53;bssid;02:11:22:33:44:55;chan;5;age_s;159841;got_ip_n;1;"
    "ip;1;ms;159849008\n"
    "Digipeater Peine>"
)
w_up = mn.parse_meshcom_wifistat(UP_REPLY)
check("t1 up: stat/rssi/ssid/localip/chan merged from all lines",
      w_up == {"stat": "up", "rssi": -53, "chan": 5, "last_disc_ms": 0,
               "ssid": "NET-A", "localip": "198.51.100.77"},
      json.dumps(w_up))
DOWN_REPLY = ("[WIFI];stat;down;rssi;-71;bssid;;chan;0;age_s;12;got_ip_n;0;ip;0;"
              "ms;99\n[WIFI];stat;last_disc_ms;42000\n")
w_down = mn.parse_meshcom_wifistat(DOWN_REPLY)
check("t2 down: state captured, no SSID invented when the chip reports none",
      w_down.get("stat") == "down" and w_down.get("last_disc_ms") == 42000
      and "ssid" not in w_down and "localip" not in w_down, json.dumps(w_down))
check("t3 junk: no [WIFI] line -> None; partial line heals to holes",
      mn.parse_meshcom_wifistat("wrong command") is None
      and mn.parse_meshcom_wifistat("") is None
      and mn.parse_meshcom_wifistat("[WIFI];garbage here") == {},
      "")

# ----------------------------------------------------------- t4 probe wiring
check("t4 engine queries --wifistat and parses it into res['wlan']",
      '"--wifistat"' in open(ENGINE, encoding="utf-8").read()
      and "res[\"wlan\"] = parse_meshcom_wifistat" in open(ENGINE, encoding="utf-8").read(),
      "")

# ---------------------------------------------------------- t5 rendering
NOW = mn.datetime(2026, 12, 8, 12, 0, 0, tzinfo=mn.timezone.utc)
infos = [
    {"port": "/dev/ttyUSB0", "role": "meshcore", "ok": True, "details": "x"},
    {"port": "/dev/ttyUSB1", "role": "meshcom", "ok": True,
     "wlan": {"stat": "up", "rssi": -53, "ssid": "NET-A", "localip": "198.51.100.77"}},
    {"port": "/dev/ttyUSB2", "role": "meshcom", "ok": True,
     "wlan": {"stat": "down", "last_disc_ms": 60000, "uptime_s": 3600}},
    {"port": "/dev/ttyUSB3", "role": "meshcom", "ok": True, "wlan": None},
]
html = mn.render_radio_devices_html(infos)
check("t5 up row green with SSID/IPv4/RSSI exactly as reported",
      '<span style="color:#7f7">up</span>' in html and "NET-A" in html
      and "198.51.100.77" in html and "-53 dB" in html, html[:400])
check("t5 down row red, dashes instead of invented SSID/IP/RSSI, "
      "disconnect approximated from uptime-last_disc",
      '<b style="color:#c33">down</b>' in html and "last disconnect 59 m 00 s ago"
      in html and "198.51.100.77" not in html.split("ttyUSB2")[1][:300], html[:900])
check("t5 meshcore row names the firmware boundary (visibility, not a data hole)",
      "kein WLAN (Repeater-FW)" in html, html[:400])
check("t5 no wifistat answer renders 'unknown', never a guess",
      ">unknown<" in html, html[:900])
order = re.findall(r"<td data-sort=\"([^\"]+)\">", html)
check("t5 sorted by station", order == sorted(order), str(order))

# --------------------------------------------------------- t6 wifi iface
td = tempfile.mkdtemp(prefix="f49-")
sysnet = os.path.join(td, "sysnet")
for name, up in (("lo", "down"), ("eth0", "up"), ("wlan0", "down")):
    os.makedirs(os.path.join(sysnet, name))
    if name == "wlan0":
        os.makedirs(os.path.join(sysnet, name, "phy80211"))
    with open(os.path.join(sysnet, name, "operstate"), "w") as f:
        f.write(up + "\n")
check("t6 wlan0 present but DOWN -> no working iface (raspi-sdr truth)",
      mn.find_wifi_iface(sysnet) is None, "")
with open(os.path.join(sysnet, "wlan0", "operstate"), "w") as f:
    f.write("up\n")
check("t6 phy80211 + operstate up -> that iface (cfg80211, no /wireless needed)",
      mn.find_wifi_iface(sysnet) == "wlan0", "")

# ------------------------------------------------------- t7 scan marker
marker = os.path.join(td, "wlan-scan-request.json")
with open(marker, "w") as f:
    f.write("{}")
check("t7 marker consumed exactly once (F24 one-shot discipline)",
      mn.consume_wlan_scan_request(marker) is True
      and not os.path.exists(marker)
      and mn.consume_wlan_scan_request(marker) is False, "")

# ------------------------------------------------------- t8 run_wlan_scan
stub = os.path.join(td, "nmcli")
with open(stub, "w") as f:
    f.write("#!/bin/sh\n"
            "echo '87:5:NET-A'\n"      # two BSSes of NET-A -> strongest wins
            "echo '40:11:NET-A'\n"
            "echo 'junkline'\n"
            "echo '55:1:NET-B'\n"
            "echo '12::NET-C'\n"       # empty channel is fine
            "echo '99:6:'\n"           # empty SSID: skip
            "exit 0\n")
os.chmod(stub, 0o755)
state = os.path.join(td, "wlan-scan.json")
res = mn.run_wlan_scan("wlan0", state_path=state, nmcli=stub, now_utc=NOW)
back = json.load(open(state, encoding="utf-8"))
check("t8 dedup strongest BSS per SSID, junk skipped, SSIDs sorted",
      [s["ssid"] for s in res["ssids"]] == ["NET-A", "NET-B", "NET-C"]
      and res["ssids"][0]["signal"] == 87 and res["ssids"][0]["chan"] == "5"
      and res["ssids"][2]["chan"] is None, json.dumps(res))
check("t8 state lands atomically with scanned_utc and error null",
      back == res and back["scanned_utc"] == "2026-12-08T12:00:00Z"
      and back["error"] is None, json.dumps(back)[:200])
stub2 = os.path.join(td, "nmcli-fail")
with open(stub2, "w") as f:
    f.write("#!/bin/sh\necho 'device not ready' >&2\nexit 3\n")
os.chmod(stub2, 0o755)
res2 = mn.run_wlan_scan("wlan0", state_path=state, nmcli=stub2, now_utc=NOW)
check("t8 nmcli failure is recorded as the error class (no exception)",
      res2["error"] == "device not ready" and res2["ssids"] == [], json.dumps(res2))
res3 = mn.run_wlan_scan("wlan0", state_path=state, nmcli=os.path.join(td, "nope"),
                        now_utc=NOW)
check("t8 missing nmcli (box without NM) also recorded, page survives",
      res3["error"], json.dumps(res3))

# ---------------------------------------------------- t9 scan block render
scan_st = {"schema": 1, "scanned_utc": "2026-12-08T11:30:00Z", "iface": "wlan0",
           "ssids": [{"ssid": "NET-A", "signal": 87, "chan": "5"},
                     {"ssid": "NET-B", "signal": None, "chan": "1"}],
           "error": None}
h0 = mn.render_wlan_scan_html({}, NOW, None)
check("t9 no working iface: honest line, no button (raspi-sdr)",
      "kein WLAN-Interface" in h0 and "wlan-scan-btn" not in h0, h0)
h1 = mn.render_wlan_scan_html({}, NOW, "wlan0")
check("t9 no scan yet is said out loud; button only with a working iface",
      "no WLAN scan yet" in h1 and 'id="wlan-scan-btn"' in h1
      and "wlan-scan-btn" not in h0, h1[:300])
h2 = mn.render_wlan_scan_html(scan_st, NOW, "wlan0")
check("t9 list with age of its facts + signal/channel columns",
      "2 SSID(s)" in h2 and "30 m 00 s ago" in h2 and "NET-B" in h2
      and "87 %" in h2, h2[:500])

# ------------------------------------------------------- t10 cron tag tag
sentinel = os.path.join(td, ".wlan-dev-last")
old_sent = mn.WLAN_DEV_SENTINEL
mn.WLAN_DEV_SENTINEL = sentinel
try:
    t1 = mn.wlan_dev_tag(infos)
    check("t10 tag fires once, quiet while steady, fires again on flap",
          t1 is not None and t1.startswith("wlan-dev ttyUSB1=up(-53 dB)")
          and mn.wlan_dev_tag(infos) is None
          and mn.wlan_dev_tag([dict(infos[1], wlan={"stat": "down"})])
          is not None, str(t1))
    check("t10 boxes without meshcom chip stay silent",
          mn.wlan_dev_tag([infos[0]]) is None, "")
finally:
    mn.WLAN_DEV_SENTINEL = old_sent

# ---------------------------------------------------------- t11 safety scan
# The plan's hard line: the browser path may queue a SCAN, nothing radio-shaping.
# Forensic word scan exactly like F37's poweroff scan and F48's apt scan.
for name, text in (("mesh-neighbors.py", open(ENGINE, encoding="utf-8").read()),
                   ("mesh-time-sync.py", open(SVC, encoding="utf-8").read()),
                   ("nginx-sites-enabled-default.conf", NGINX_TXT),
                   ("lighttpd-mesh-dashboard.conf", LIGHTY_TXT)):
    hit = [w for w in ("setpwd", "setssid", "wifiset") if w in text]
    check(f"t11 {name} carries no radio-config word", not hit, str(hit))
ws_code = code_only(WS_TXT)
check("t11 the SSH helper IS the config path (words appear there by design)",
      "setpwd" in ws_code and "setssid" in ws_code, "")
check("t11 helper asks blind and uses the flock window",
      "read -rs" in WS_TXT and 'flock -n 9' in WS_TXT
      and "/var/lock/meshcore-" in WS_TXT, "")
r = subprocess.run(["bash", WS, "/dev/ttyUSB0", "NET-A", "S3cret"],
                   capture_output=True, text=True)
check("t11 a password as third argument is refused by usage (never consumed)",
      r.returncode == 2 and "S3cret" not in (r.stdout + r.stderr),
      f"rc={r.returncode}")
r2 = subprocess.run(["bash", WS], capture_output=True, text=True)
check("t11 bare call -> usage, rc 2", r2.returncode == 2, str(r2.returncode))

# --------------------------------------------------------- t12 helper core
# Extract the embedded python (the serial transaction) and drive it against a
# pty pair. The password's only legal path is stdin; the chip sees it over the
# serial line (that is the job) — operator output must stay free of it.
m = re.search(r"cat >\"\$HELPER\" <<'PYEOF'\n(.*?)\nPYEOF", WS_TXT, re.S)
check("t12 embedded serial helper present", m is not None, "")
core = os.path.join(td, "wifi-set-core.py")
with open(core, "w", encoding="utf-8") as f:
    f.write(m.group(1))
master, slave = os.openpty()
slave_name = os.ttyname(slave)


def feed():
    """fake MeshCom console: reply [WIFI] up + IP after --wifistat arrives."""
    seen = b""
    deadline = time.time() + 30
    while time.time() < deadline:
        try:
            data = os.read(master, 4096)
        except OSError:
            break
        seen += data
        if b"--wifistat" in seen:
            os.write(master, b"\r\n[WIFI];stat;up;rssi;-40;localip;198.51.100.77\r\n")
            break
    return seen


import threading  # noqa: E402
collected = {}
th = threading.Thread(target=lambda: collected.setdefault(
    "seen", feed()), daemon=True)
th.start()
proc = subprocess.run([sys.executable, core, slave_name, "NET-A"],
                      input="S3cret-PW\n", capture_output=True, text=True,
                      timeout=60)
th.join(timeout=15)
seen = collected.get("seen", b"")
check("t12 serial sequence: setssid -> setpwd -> save -> wifistat",
      all(w in seen for w in (b"--setssid NET-A", b"--setpwd ", b"--save",
                              b"--wifistat")), seen[:200])
check("t12 argv carries no password (tty+ssid only); stdin does",
      "S3cret-PW" not in " ".join(sys.argv) and b"S3cret-PW" in seen, "")
check("t12 operator output states result, not the password",
      proc.returncode == 0 and "S3cret-PW" not in proc.stdout
      and "ssid=NET-A" in proc.stdout and "ip=198.51.100.77" in proc.stdout,
      proc.stdout[:200])
os.close(master)
os.close(slave)

# -------------------------------------------------- t13 service, live queue
sock_free = socket.socket()
sock_free.bind(("127.0.0.1", 0))
port = sock_free.getsockname()[1]
sock_free.close()
env = dict(os.environ)
env.update({"MESHBOX_WLAN_SCAN_REQUEST": os.path.join(td, "svc-marker.json"),
            "MESHBOX_WLAN_SCAN_STAMP": os.path.join(td, ".svc-last")})
svc = subprocess.Popen([sys.executable, SVC, "127.0.0.1", str(port)], env=env,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
try:
    def post(path):
        req = urllib.request.Request(f"http://127.0.0.1:{port}{path}",
                                     method="POST", data=b"")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2) as r:
                if r.status == 200:
                    break
        except OSError:
            time.sleep(0.2)
    s1, j1 = post("/wlan-scan")
    s2, j2 = post("/wlan-scan")
    consumed = mn.consume_wlan_scan_request(env["MESHBOX_WLAN_SCAN_REQUEST"])
    s3, j3 = post("/wlan-scan")
    s4, j4 = post("/no-such-route")
    check("t13 first press queues the marker (202), service scanned NOTHING itself",
          s1 == 202 and j1.get("queued") is True and consumed is True,
          f"s1={s1} j1={j1}")
    check("t13 re-press while pending = queued once, not doubled",
          s2 == 202 and j2.get("queued") is True, f"s2={s2}")
    check("t13 after the engine consumed it, the 60 s cooldown refuses (429)",
          s3 == 429 and j3.get("skipped") is True, f"s3={s3} j3={j3}")
    check("t13 unknown POST paths still 404 (no open door)", s4 == 404, str(s4))
finally:
    svc.terminate()
    try:
        svc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        svc.kill()

# ----------------------------------------------------------- t14 version
check("t14 version >= 1.49.0 and FEATURES.md documents F49",
      re.fullmatch(r"1\.\d+\.\d+", mn.MESHBOX_VERSION) is not None
      and int(mn.MESHBOX_VERSION.split(".")[1]) >= 49
      and re.search(r"^## F49 ·", open(FEATURES, encoding="utf-8").read(), re.M)
      is not None, mn.MESHBOX_VERSION)

print(f"\nF49: {len(PASS)} checks passed")
