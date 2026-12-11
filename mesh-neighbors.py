#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""
mesh-neighbors.py - fetch MeshCore repeater neighbor list over serial, publish to web.

Runs on the DK0MAV mc2-Peine-Node raspi, normally invoked every minute
by cron through /usr/local/bin/meshcli-neighbors.sh. Must run with the python of
/opt/venvs/meshcore-venv (pyserial is provided by it).

Probe: every run ALL ports under PORTS_GLOB are probed under per-port flocks
(/var/lock/meshcore-ttyUSBN.lock) so an interactive session on one port never blocks the
other. Each port is woken with a bare CR, then answered to "neighbors":
 - reply contains neighbor lines or "-none-"  -> role = MeshCore repeater
   (see MeshCore firmware, examples/simple_repeater/MyMesh.cpp::formatNeighborsReply:
    {pubkey-prefix}:{secs_ago}:{snr*4}; at most 8 entries, newest first; duplicates are
    possible in the raw list, so we keep only the newest observation per node)
   The repeater is additionally queried with "get name" and "ver" for its details.
 - otherwise the port is answered to "--info"; a parseable MeshCom info block
   ("MeshCom x.y (build: ...)" + Call/NAME/TIME lines) -> role = MeshCom.

Clock: each MeshCore port is also queried with "clock" (reply "HH:MM - DD/M/YYYY UTC",
minute precision). When the device lags the Pi by more than CLOCK_SYNC_LAG_S it gets
"time <epoch>" and is marked auto-synced on the page; a device running ahead only gets
a hint, because the MeshCore console accepts forward moves only. Each MeshCom port is
queried with "--pos" (reply "...DATE: YYYY.MM.DD HH:MM:SS LT"), converted to UTC using
its configured "UTC-OFF" from --info and shown as a delta; that unit keeps its own RTC
via NTP, so the Pi only reports it. System NTP state comes from timedatectl.
F24 adds manual per-row sync: a Clock & NTP row button POSTs the visitor's epoch to
mesh-time-sync.py, which writes a one-shot marker (settime-request.json) that the next
run consumes — "time <epoch>" on MeshCore (verified by an immediate "clock" re-read) or
"--settime yyyy.mm.dd hh:mm:ss" in device-local time on MeshCom (verified by a "--pos"
re-read); the outcome shows in that row's status cell.

The neighbor table is one merged list of every node ever heard (state in nodes-ever.json):
this run's rows add the live SNR, older rows show their last-seen age plus best/worst
SNR and sightings. It is sourced from whichever port classified as MeshCore, so a USB
port swap between the two Heltec units is absorbed automatically (the persisted mapping
and stale handling live in ports.json, see /var/lib/meshcore).

Outputs (written directly; files must exist with write permission for the box user):
    /var/www/html/meshbox.html     HTML page embedded into index.html:
        merged neighbor table, PiUPS+ power section (electrical values + status),
        USB serial device table, network interfaces table (F26: state + all
        IPv4/IPv6 addresses with scope/lease labels from iproute2 JSON, F36: the
        self-heal note under it when an interface stays IPv4-less),
        clock/NTP status, temperatures table (F25: the
        SoC sensor via thermal sysfs with vcgencmd fallback + permanent
        absolute min/max in temps-ever.json).

The PiUPS+ section (F11) does not touch the I2C bus at all: it parses the tail of
the piupsmonitor debug log (LogLevel=debug). F15 moved that log off the SD card;
F16 moves the LIVE log to tmpfs (/run/piupsmonitor/live.log) so ~800 MB/day of full
debug stays in RAM — zero flash reads, values <= ~1 s old. A compact forensic copy is
persisted on the USB stick at /var/log/piupsmonitor-logs/piupsmonitor.log by the
piups-log-relay service (status bits on change, full reading snapshot every 5 s), so
power-loss post-mortems still have a <=5 s cadence. The daemon logs the six status flags
on every I2C read and the five electrical readings (U_Bat, I_Rasp, U_USB, U_USV, U_Ext)
once per second; we take the newest value + timestamp per field from a 64 KB tail of
the live log.
"""

import fcntl
import glob
import html as htmllib
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone

# ============================================================================
# CONFIG — the only part of this file an operator normally edits.
# Node identity, paths and probe/timing tunables live here, everything below
# is mechanics. Keep derived paths (os.path.join) as they are so a single
# change to WWW_DIR or STATE_DIR moves every file at once.
# ============================================================================

# Station identity shown in the header line of the generated page: the MeshCore
# repeater's name + own uplink frequency, and the MeshCom unit's name + 70 cm
# frequency (reference only — the probe itself uses neither MeshCom value).
NODE_NAME = "Amateurfunk Peine FTZ"
MESHCORE_FREQ = "869.618 MHz"
MESHCOM_NAME = 'DK0MAV-12 "Digipeater Peine"'
MESHCOM_FREQ = "433.175 MHz"

# Serial probe: which ports to look at, console baud, and the quiet period that
# marks a reply complete (replies arrive in one burst, we read until the line
# has been silent this long).
PORTS_GLOB = "/dev/ttyUSB*"
BAUD = 115200
QUIET_MS = 500

# Output: the generated page (index.html embeds it) and the per-port lock files
# that keep the cron probe and an interactive meshcli console apart.
WWW_DIR = "/var/www/html"
# F51: the two page areas are named after the box, not after the first table the
# dashboard ever showed: meshbox.html (public) and meshbox-admin.html (admin).
PUBLIC_PAGE_NAME = "meshbox.html"
ADMIN_PAGE_NAME = "meshbox-admin.html"
HTML_OUT = os.path.join(WWW_DIR, PUBLIC_PAGE_NAME)
# F50: ONE render yields TWO page areas — the public page (port 80, readable from
# Hamnet, no write controls) and the admin page (mTLS listener :8443, write
# controls present). The admin page is always the sibling of HTML_OUT named
# ADMIN_PAGE_NAME (see admin_out_path), so a box that moves WWW_DIR — or a
# test that redirects HTML_OUT — moves both areas together.
# PAGE_MODE selects what a run publishes: "both" (default), or for the test
# harness "admin"/"public" which put that single variant at HTML_OUT unchanged.
PAGE_MODE = "both"

# F50: markup only the admin area may show is wrapped in these markers, so the
# two variants come from one render pass (no second template world, no second
# read of the devices). The public page is then byte-identical to the admin page
# outside the wrapped regions — which is what makes the forbidden-word scan in
# test-f50 meaningful.
ADMIN_START = "<!--F50-ADMIN-START-->"
ADMIN_END = "<!--F50-ADMIN-END-->"


def admin_only(markup):
    """F50: mark markup as admin-area only (stripped from the public page)."""
    return ADMIN_START + markup + ADMIN_END if markup else ""


def admin_out_path():
    """F50: the admin page is the sibling of the public page. One rule, so any
    redirect of HTML_OUT (box config `www_dir`, test harness) moves both areas."""
    return os.path.join(os.path.dirname(HTML_OUT) or ".", ADMIN_PAGE_NAME)


# F51: each area names itself and links to its sibling, so a person standing in
# one page can reach the other without knowing ports or paths. The public page
# cannot know which address the visitor typed (LAN or Hamnet), so AREA_JS fills
# the admin href in from location.hostname; the admin page links back relatively
# because both areas share one doc root and are served by the :8443 vHost too.
PUBLIC_AREA_MARKUP = (
    '<div class="area-line">'
    '<span class="area-badge area-public">public area</span>'
    '<a class="area-link" id="area-link">admin area &middot; needs client '
    'certificate</a><span class="area-hint" id="area-hint"></span>'
    '</div>')
ADMIN_AREA_MARKUP = (
    '<div class="area-line">'
    '<span class="area-badge">admin area</span>'
    '<a class="area-link" href="/' + PUBLIC_PAGE_NAME + '">&larr; public page</a>'
    '</div>')

AREA_JS = """
/* F51: the admin listener is the same host, port 8443, HTTPS with a client
   certificate. The engine cannot know which address was typed (LAN or Hamnet),
   so the browser supplies it. No write endpoint is named here. */
(function () {
    var a = document.getElementById('area-link');
    if (!a) { return; }
    a.href = 'https://' + location.hostname + ':8443/';
    var hint = document.getElementById('area-hint');
    if (hint) { hint.textContent = ' (' + location.hostname + ':8443)'; }
})();
"""


def _area_title(page, area):
    """F51: one <title> per document: the box's base title (box config `title`)
    plus which area this file is. Inserted verbatim, like the base title."""
    want = "<title>" + PAGE_TITLE + " \u2014 " + area + "</title>"
    return re.sub(r"<title>.*?</title>", lambda _m: want, page, count=1)


def split_admin_areas(page):
    """F50: (public_page, admin_page) from one marked-up render."""
    public = re.sub(re.escape(ADMIN_START) + ".*?" + re.escape(ADMIN_END),
                    "", page, flags=re.S)
    admin = page.replace(ADMIN_START, "").replace(ADMIN_END, "")
    # The area is stated in the document itself: no guessing which file a browser
    # or a test is looking at, and the badge is visible to a human (F51: both
    # areas wear a badge, not only the admin one, and both link to their sibling).
    public = public.replace("<body>", '<body data-area="public">\n'
                            + PUBLIC_AREA_MARKUP, 1)
    admin = admin.replace("<body>", '<body data-area="admin">\n'
                          + ADMIN_AREA_MARKUP, 1)
    public = _area_title(public, "public")
    admin = _area_title(admin, "admin")
    return public, admin

# ============================================================================
# F27: optional per-box overlay (second-box rollout). box-config.json sits
# next to this script - same pattern as mesh-node-names.json - so ONE engine
# file serves several boxes. Every key is optional; anything absent keeps the
# DK0MAV values above, so the original box needs no file at all. Private
# branding (station names, identities, QRGs) lives in this file on each box -
# the public repo ships only an example with placeholders.
#   { "title": "...",          -> HTML <title> base (inserted verbatim, keep
#                                HTML-safe). F51: the engine appends the area, so
#                                the box's own text stays and the browser tab
#                                still tells the two pages apart.
#     "station": "...",        -> header <h2> prefix (verbatim, HTML-safe)
#     "node_name": "...", "meshcore_freq": "...",
#     "meshcom_name": "...", "meshcom_freq": "...",
#     "ports_glob": "/dev/ttyACM*",
#     "www_dir": "/var/www/mesh",
#     "bar_min": -20.0, "bar_max": 8.0,   (F30: SNR bar scale, see snr_bar)
#     "node_names": { "AABB0011": "Some Node", ... },   (F29: manual key ->
#         display-name map, merged over mesh-node-names.json; config wins)
#     "apt_source_names": { "198.51.100.30": "cache host", ... },  (F41: which
#         machine stands behind each package-source address; empty = the page
#         shows the bare address, since machine names are station identity)
#     "git_rev_file": "/var/lib/meshcore/git-rev.txt",  (F45: where the deploy
#         wrote the full git hash shown in the page footer; the default is that
#         exact path, the key exists for test/override cases)
#     "mirror_manifest_file": "/var/lib/meshcore/mirror-latest.json",  (F47: the
#         F44 mirror script's manifest, shown as the "Backup mirror" block)
#     "mirror_script": "/usr/local/bin/meshbox-mirror.sh",  (F47: presence of this
#         file is what makes "installed, never run" appear instead of no block)
#     "net_heal": { "iface": "wlan0", "after_min": 5, "cooldown_min": 10,
#                   "max_attempts": 6, "keep_min": 1440 } }  (F36: network
#         self-heal tuning; "iface": "" switches it off, and no overlay key can
#         add commands - the repair ladder is fixed in the engine)
BOX_CONFIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "box-config.json")


def _load_box_config():
    try:
        with open(BOX_CONFIG_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        # before log() exists; cron redirects stderr into the log file anyway
        print(f"warning: ignoring {BOX_CONFIG_FILE}: {e}", file=sys.stderr)
        return {}


_BOX = _load_box_config()
if isinstance(_BOX.get("node_name"), str):
    NODE_NAME = _BOX["node_name"]
if isinstance(_BOX.get("meshcore_freq"), str):
    MESHCORE_FREQ = _BOX["meshcore_freq"]
if isinstance(_BOX.get("meshcom_name"), str):
    MESHCOM_NAME = _BOX["meshcom_name"]
if isinstance(_BOX.get("meshcom_freq"), str):
    MESHCOM_FREQ = _BOX["meshcom_freq"]
if isinstance(_BOX.get("ports_glob"), str):
    PORTS_GLOB = _BOX["ports_glob"]
if isinstance(_BOX.get("www_dir"), str):
    WWW_DIR = _BOX["www_dir"]
    HTML_OUT = os.path.join(WWW_DIR, PUBLIC_PAGE_NAME)
# F50: a box without the mTLS listener (or a test rig) can pin which area a run
# publishes; anything other than admin/public keeps the default "both".
if _BOX.get("page_mode") in ("admin", "public"):
    PAGE_MODE = _BOX["page_mode"]
if os.environ.get("MESHBOX_PAGE_MODE") in ("admin", "public"):
    PAGE_MODE = os.environ["MESHBOX_PAGE_MODE"]
# Page furniture defaults (the h2 default keeps the &sup2; entity, so these
# are inserted verbatim - config authors keep them HTML-safe).
PAGE_TITLE = _BOX.get("title") if isinstance(_BOX.get("title"), str) \
    else "DK0MAV MeshBox"
STATION = _BOX.get("station") if isinstance(_BOX.get("station"), str) \
    else "DK0MAV mc&sup2;-Peine-Node"
# sysfs tty glob for the USB tables/watchdog follows the serial family the
# box actually uses (/dev/ttyACM* -> /sys/class/tty/ttyACM*).
TTY_SYS_GLOB = "/sys/class/tty/" + os.path.basename(PORTS_GLOB)
# F30: SNR bar scale (dB). Optional overlay keys bar_min/bar_max (numbers);
# defaults span the decodable-to-saturated window of these MeshCore QRGs.
_BAR_MIN, _BAR_MAX = _BOX.get("bar_min"), _BOX.get("bar_max")
BAR_MIN = float(_BAR_MIN) if isinstance(_BAR_MIN, (int, float)) else -20.0
BAR_MAX = float(_BAR_MAX) if isinstance(_BAR_MAX, (int, float)) else 8.0


def lock_file_for(port):
    return f"/var/lock/meshcore-{os.path.basename(port)}.lock"

# State + name map: the all-nodes-ever history, the persisted port->role mapping
# (survives USB port swaps) and the USB watchdog state machine all live in
# STATE_DIR; mesh-node-names.json sits next to this script (start from
# deploy/mesh-node-names.example.json in the meshbox repo).
NAMES_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mesh-node-names.json")
STATE_DIR = "/var/lib/meshcore"
NODES_EVER_FILE = os.path.join(STATE_DIR, "nodes-ever.json")
# F32: same all-nodes-ever idea for the MeshCom side (433 cm-wave mesh). The
# device's own --mheard memory is only a 12 h window; our state persists.
MESHCOM_EVER_FILE = os.path.join(STATE_DIR, "meshcom-nodes-ever.json")
# F31: prefix(8 hex) -> full 64-hex public key, refreshed on demand from the
# public map.meshcore.io database (mesh-keymap.py); box-local, no secrets —
# every key in it is already public on the map.
KEY_MAP_FILE = os.path.join(STATE_DIR, "mesh-keys.json")
# F31: outcome of the last key lookup run, written by mesh-keymap.py (and by
# the time-sync service when it refuses a too-early refresh).
KEYMAP_STATUS_FILE = os.path.join(STATE_DIR, "keymap-status.json")
# F35: automatic prefix -> advertised name (adv_name) taken from the same
# map.meshcore.io list as the keys, written by mesh-keymap.py. Lowest priority
# in name resolution: the manual maps (mesh-node-names.json, box-config
# "node_names") always win over auto names.
AUTO_NAMES_FILE = os.path.join(STATE_DIR, "mesh-names-auto.json")
PORTS_FILE = os.path.join(STATE_DIR, "ports.json")
USB_STATE_FILE = os.path.join(STATE_DIR, "usb-state.json")
# --------------------------------------------------------------------------- F45
# F45: the meshbox software carries a Semantic Versioning number (SemVer 2.0.0).
#      Policy: MINOR increases with every deployed feature - the number IS the
#      F-number of that feature (F45 -> 1.45.0); PATCH increases for fix-only
#      deployments; MAJOR is reserved for breaking changes of the config or
#      state-file formats. Bump it here with each feature; the page footer,
#      FEATURES.md and CHANGELOG.md must agree with it.
#      The rule is checked, not remembered: test-f47 t1 compares this minor
#      against the newest `## F<id> ·` heading in FEATURES.md. It therefore
#      does not matter whether a feature changes engine code at all - F54
#      (TLS 1.3 only, one nginx line) bumps the version to 1.54.0 with this
#      file otherwise unchanged, and 52/53 stay unused gaps like F40.
MESHBOX_VERSION = "1.54.0"
MESHBOX_REPO_URL = "https://github.com/sho81/meshbox"
# Full git hash of what is deployed: the box has no repo checkout, so the
# deploy step writes `git rev-parse HEAD` into this box-local file. Missing or
# malformed content renders as "unknown" — a footer that lies is worse than
# no footer. box-config key "git_rev_file" may relocate it.
GIT_REV_FILE = (_BOX["git_rev_file"]
                if isinstance(_BOX.get("git_rev_file"), str)
                else os.path.join(STATE_DIR, "git-rev.txt"))
TEMPS_STATE_FILE = os.path.join(STATE_DIR, "temps-ever.json")
# F36: outage/outcome history of the network self-heal (episode counters + the last
# attempts with their exit codes). Reset = delete the file.
NET_HEAL_STATE_FILE = os.path.join(STATE_DIR, "net-heal.json")

# F37: reboot policy — history of reboots this engine caused or observed, plus the
# counter budget (weekly plan, minimum interval). Reset = delete the file.
REBOOT_STATE_FILE = os.path.join(STATE_DIR, "reboot.json")
# F37: written immediately before a sanctioned reboot. Surviving boot proves the
# reboot was ours; a boot without this marker is reported as "unexpected boot".
REBOOT_MARKER_FILE = os.path.join(STATE_DIR, "reboot-marker.json")

# F25: temperature sources. Primary are the kernel thermal zones (millidegrees
# in sysfs); vcgencmd measure_temp is the fallback reader for the same SoC
# sensor when no zone is exposed. Both stay well below the 100 s cron budget.
THERMAL_GLOB = "/sys/class/thermal/thermal_zone*"
VCGENCMD = "/usr/bin/vcgencmd"

# F26: network interface snapshot via iproute2 JSON (`ip -j addr show` +
# `ip -j route show`, one read each per run).
IP_CMD = "/usr/sbin/ip"

# F36: network self-heal (functions further down in this file). Trigger was the
# 2026-11-29 incident: the router steered wlan0 to a DFS channel, the association
# was rejected and the WLAN chip (brcmfmac) lost its scan capability - wlan0 stayed
# administratively up but never got an IPv4 back for 26 h, and NetworkManager never
# retried because every scan came back dead (`brcmf_cfg80211_scan: scan error
# (-52)`). F26 only showed that symptom; F36 acts inside the same cron-minute loop
# as the USB watchdog: after NET_HEAL["after_min"] consecutive minutes without an
# IPv4 on the tracked interface it runs one ladder step, waits cooldown_min, and
# stops after max_attempts until the link is back (then the episode resets).
NET_HEAL_DEFAULTS = {
    "iface": "wlan0",       # tracked interface ("" = feature off)
    "after_min": 5,         # consecutive minutes without IPv4 before acting
    "cooldown_min": 10,     # minutes between two attempts
    "max_attempts": 6,      # attempts per outage episode (then wait for the link)
    "keep_min": 1440,       # how long attempts stay visible on the page
    # F37: optional fourth ladder rung (see REBOOT_DEFAULTS). Off unless the box
    # config asks for it; one reboot per outage episode by default.
    "reboot_as_last_resort": False,
    "max_reboots_per_episode": 1,
}
# F36: the repair ladder. "{iface}" in every argument is replaced by the tracked
# interface name. Only these binaries are ever executed, always through `sudo -n`
# (this box runs the engine as its own user with passwordless sudo), and the ladder
# is fixed in this file - box-config.json can turn the feature off or retune the
# thresholds, but can never add commands or arguments.
NET_HEAL_LADDER = (
    # step 1: cheap link bounce - enough when only the supplicant gave up
    ("link bounce",
     [["ip", "link", "set", "{iface}", "down"], ["sleep", "3"],
      ["ip", "link", "set", "{iface}", "up"]]),
    # step 2: the one that fixed 2026-11-29 - full driver reload. brcmfmac cannot go
    # on its own: the chip flavour module holds the reference (brcmfmac_cyw on the Pi
    # 3B+ of DK0MAV, brcmfmac_wcc on the Pi 4B of the second box - both verified live), so
    # the whole chain leaves and comes back. Removing a flavour that is not loaded is
    # a plain no-op (rc 0), and `modprobe brcmfmac` pulls the right flavour back in.
    # eth0/Hamnet is untouched: the operator keeps SSH while this runs.
    ("driver reload",
     [["ip", "link", "set", "{iface}", "down"],
      ["modprobe", "-r", "brcmfmac_cyw"], ["modprobe", "-r", "brcmfmac_wcc"],
      ["modprobe", "-r", "brcmfmac"], ["modprobe", "-r", "brcmutil"],
      ["modprobe", "brcmfmac"], ["sleep", "5"],
      ["ip", "link", "set", "{iface}", "up"]]),
    # step 3: the reload healed the chip but NetworkManager stayed idle (that is
    # exactly what it did on 2026-11-29) - ask it for the best known connection.
    ("wifi reconnect",
     [["nmcli", "device", "connect", "{iface}"], ["sleep", "8"]]),
    # F37 rung 4: the case that survived all three rungs (a stalled chip can also
    # need a full boot to come back) - reboot instead of giving up. No argv here on
    # purpose: the reboot is executed by reboot_execute(), never through the command
    # loop, so no allowlist entry can turn it into a shutdown. Gated by
    # cfg["reboot_as_last_resort"] (off by default) and by the F37 budget below.
    ("reboot", []),
)
# F36: only these binaries may be executed; "sleep" runs in-process. "systemctl" is
# deliberately NOT among them - it would open poweroff/halt as its arguments.
NET_HEAL_ALLOWED = ("ip", "modprobe", "nmcli", "wpa_cli", "sleep")
NET_HEAL_TOOL_DIRS = ("/usr/sbin", "/usr/bin", "/sbin", "/bin")
# F36: self-heal tuning. Overlay key "net_heal" (numbers + interface name only, no
# commands - the repair ladder above is fixed in this file). "iface": "" turns the
# whole feature off, which is what a box without that interface (or an operator who
# wants no privileged commands in the cron job) sets. Junk values fall back to the
# defaults; NET_HEAL_LADDER is never touched by configuration.
_NET_HEAL = _BOX.get("net_heal") if isinstance(_BOX.get("net_heal"), dict) else {}
NET_HEAL = dict(NET_HEAL_DEFAULTS)
if isinstance(_NET_HEAL.get("iface"), str):
    NET_HEAL["iface"] = _NET_HEAL["iface"]
for _hk, _hmin in (("after_min", 1), ("cooldown_min", 1), ("max_attempts", 1),
                   ("keep_min", 5)):
    _hv = _NET_HEAL.get(_hk)
    NET_HEAL[_hk] = (int(_hv) if isinstance(_hv, int) and not isinstance(_hv, bool)
                     and _hv >= _hmin else NET_HEAL_DEFAULTS[_hk])
# F37: net-heal may escalate to a reboot as its fourth rung, but only when the box
# config explicitly asks for it. Off by default so F36 behaviour never changed
# without somebody opting in. max_reboots_per_episode is the flapping guard.
_rv = _NET_HEAL.get("reboot_as_last_resort")
NET_HEAL["reboot_as_last_resort"] = _rv if isinstance(_rv, bool) else NET_HEAL_DEFAULTS["reboot_as_last_resort"]
_rv = _NET_HEAL.get("max_reboots_per_episode")
NET_HEAL["max_reboots_per_episode"] = (
    int(_rv) if isinstance(_rv, int) and not isinstance(_rv, bool) and _rv >= 0
    else NET_HEAL_DEFAULTS["max_reboots_per_episode"])

# --------------------------------------------------------------------------- F37
# F37: reboot policy. Trigger for this feature was mundane: apt-daily-upgrade
# installs updates on its own, but the box had not booted for 44 days, so the
# installed 6.18.60 kernel had never been started. On a remote box that cannot be
# powered back on (Pi 3B+ has no Wake-on-LAN, the PiUSV+ has no wake register -
# verified 2026-12-02 by reading its firmware string "v0.1.6 klu"), the one rule is:
#
#     NEVER a shutdown, only a reboot.
#
# That rule is enforced in three places: sudoers refuses poweroff/halt/shutdown for
# the service account (and every KI agent using it), this file only ever runs the
# single hard-coded command below, and test-f37.py fails the build if a shutdown
# command appears anywhere in the repo. box-config.json tunes thresholds and the
# window; it cannot add, change or reorder a command.
REBOOT_DEFAULTS = {
    "enable": True,
    "dry_run": True,          # announce only; flipping this is the opt-in to reboot
    "window_dow": 6,          # maintenance window weekday, Monday=0 (6 = Sunday)
    "window_hm": (3, 15),     # window start in UTC (03:15 UTC = 04:15 CET/05:15 CEST)
    "window_tolerance_min": 90,
    "max_per_week": 1,        # planned reboots per ISO-ish week (7 d rolling)
    "min_interval_h": 20,     # hours since the last reboot this engine caused
    "bat_min_mv": 3800,       # do not boot at a sagging battery (PiUSV+ reading)
    "soc_max_c": 70,          # SoC must be cool - a hot box is busy or failing
    "min_free_mb": 150,       # headroom on / for the update/boot plumbing
    "max_stale_s": 120,       # piups readings must be current to judge the battery
    "mark_keep_min": 1440,    # how long a reboot entry stays visible on the page
    # Address the box is reserved for at the DHCP server. Empty = not configured,
    # and then no reboot happens at all: a box that answers under a different
    # address afterwards cannot be reached, seen on 2026-12-02 on DK0MAV where the
    # address went .195 -> .24 and both access paths were gone.
    "reserved_v4": "",
}
_BOX_REBOOT = _BOX.get("reboot") if isinstance(_BOX.get("reboot"), dict) else {}
REBOOT = dict(REBOOT_DEFAULTS)
for _rk in ("enable", "dry_run"):
    _rv = _BOX_REBOOT.get(_rk)
    REBOOT[_rk] = _rv if isinstance(_rv, bool) else REBOOT_DEFAULTS[_rk]
for _rk, _rmin in (("window_dow", 0), ("window_tolerance_min", 5), ("max_per_week", 1),
                   ("min_interval_h", 1), ("bat_min_mv", 0), ("soc_max_c", 0),
                   ("min_free_mb", 0), ("max_stale_s", 10), ("mark_keep_min", 5)):
    _rv = _BOX_REBOOT.get(_rk)
    REBOOT[_rk] = (int(_rv) if isinstance(_rv, int) and not isinstance(_rv, bool)
                   and _rv >= _rmin else REBOOT_DEFAULTS[_rk])
# "window": "Sun 03:15" (UTC). Anything malformed keeps the default slot.
_WINDOW_DAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
_win = _BOX_REBOOT.get("window")
if isinstance(_win, str):
    _wm = re.match(r"^\s*(mon|tue|wed|thu|fri|sat|sun)\w*\s+(\d{1,2}):(\d{2})\s*$",
                   _win.lower())
    if _wm and int(_wm.group(2)) < 24 and int(_wm.group(3)) < 60:
        REBOOT["window_dow"] = _WINDOW_DAYS[_wm.group(1)]
        REBOOT["window_hm"] = (int(_wm.group(2)), int(_wm.group(3)))
# The only command this feature is able to run. Deliberately NOT on the F36 command
# allowlist: `systemctl` there would also open poweroff/halt. `reboot` (not
# `reboot now`) is what systemctl accepts; a time argument would mean `shutdown`,
# which this box must never run.
REBOOT_CMD = ("systemctl", "reboot")
# F37: the address this box is reachable at - reserved for its MAC at the DHCP
# server. A reboot without it is a blind flight (the 2026-12-02 drill on DK0MAV
# lost every path to the box because the address changed after the reboots).
_rv4 = str(_BOX_REBOOT.get("reserved_v4") or "").strip()
REBOOT["reserved_v4"] = _rv4 if re.match(r"^\d{1,3}(\.\d{1,3}){3}$", _rv4) else ""
_WINDOW_DAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
# F37: token list for the repo scan in test-f37.py — nothing below these words may
# ever be executed on a box.
REBOOT_FORBIDDEN_CMDS = ("poweroff", "halt", "shutdown")

# Time sync: a MeshCore device clock lagging the Pi by more than this gets
# "time <epoch>" pushed to it (forward moves only — the console refuses them).
CLOCK_SYNC_LAG_S = 120

# F39: how far `now - /proc/uptime` may sit from the pass time before a boot
# record counts as "clock was not synchronised yet". On this box NTP steps the
# clock by minutes to hours after boot, so early timestamps are meaningless.
CLOCK_SKEW_WARN_S = 120

# F24: manual per-row time sync. mesh-time-sync.py writes a one-shot request
# marker here when a Clock & NTP row button targets a serial device; this engine
# consumes it during the next cron run (probe applies it under the per-port
# flock and verifies immediately). Requests older than this are dropped.
SETTIME_REQUEST = os.path.join(STATE_DIR, "settime-request.json")
SETTIME_MAX_AGE_S = 900
# F49: the "WLAN scan" button queues a marker through the loopback service
# (mesh-time-sync.py) — same one-shot pattern as F24's settime marker. The engine
# consumes it in the next run and takes one SSID snapshot via nmcli; the cooldown
# (60 s) lives service-side, here only the consumption discipline. The snapshot
# goes to wlan-scan.json, apart from the selection books — like F48's sidecar.
WLAN_SCAN_REQUEST = os.path.join(STATE_DIR, "wlan-scan-request.json")
WLAN_SCAN_STATE = os.path.join(STATE_DIR, "wlan-scan.json")
# Sentinel for the cron-ok tag: the state text of the radio chips' WLAN status;
# a tag fires only when it CHANGES (flaps visible, steady state quiet).
WLAN_DEV_SENTINEL = os.path.join(STATE_DIR, ".wlan-dev-last")

# PiUPS+ power section: the debug log to tail (live log on tmpfs since F16, see
# note further down) and how many bytes of its tail to parse (~5 s at the
# daemon's debug rate). Data older than PIUPS_STALE_S renders as a red
# "daemon down?" warning.
PIUPS_LOG = "/run/piupsmonitor/live.log"
PIUPS_TAIL_BYTES = 65536
PIUPS_STALE_S = 90

LINE_RE = re.compile(r"\b([0-9A-Fa-f]{8}):(\d{1,10}):(-?\d+)\b")


def _sanitize(msg):
    # F23: keep the log pure printable ASCII — any control char (NUL holes,
    # serial fragments echoed into warnings) would make grep/less treat the
    # whole log file as binary. Each offending char becomes a "?".
    return "".join(c if 0x20 <= ord(c) <= 0x7e else "?" for c in str(msg))


def log(msg):
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    print(f"[{ts}] {_sanitize(msg)}", flush=True)


def humanize_secs(s):
    if s < 60:
        return f"{s} s"
    if s < 3600:
        return f"{s // 60} m {s % 60:02d} s"
    if s < 86400:
        return f"{s // 3600} h {(s % 3600) // 60:02d} m"
    return f"{s // 86400} d {(s % 86400) // 3600:02d} h"


# F29: manual key-prefix -> display-name resolution may also live inside
# box-config.json ("node_names" dict); those entries are merged OVER the
# mesh-node-names.json map (config wins on conflicts, file stays optional).
_BOX_NAMES = _BOX.get("node_names") if isinstance(_BOX.get("node_names"), dict) else {}


def load_names():
    # F35 priority chain: map-derived auto names < mesh-node-names.json <
    # box-config node_names. Missing/empty auto map is normal (no lookup run
    # yet) and stays silent; a corrupt one gets a warning, like the others.
    names = {}
    try:
        with open(AUTO_NAMES_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            names = {str(k).upper(): str(v) for k, v in data.items()}
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as e:
        log(f"warning: no valid auto name map at {AUTO_NAMES_FILE} ({e})")
    try:
        with open(NAMES_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        names.update({str(k).upper(): str(v) for k, v in data.items()})
    except (OSError, ValueError) as e:
        log(f"warning: no valid name map at {NAMES_FILE} ({e})")
    names.update({str(k).upper(): str(v) for k, v in _BOX_NAMES.items()})
    return names


def load_key_map(path):
    # F31: prefix(8 hex) -> full public key map (mesh-keymap.py output);
    # {} when missing or broken — links are an enhancement, never a hard dep.
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return {str(k).upper(): str(v).lower()
                    for k, v in data.items() if str(k) and str(v)}
    except (OSError, ValueError) as e:
        log(f"warning: no valid key map at {path} ({e})")
    return {}


def node_link_url(key, full):
    # F31: deep link for a node whose FULL public key is known. The map
    # frontend only opens a node popup for a full 64-hex ?public_key= (prefix
    # queries are ignored by its API), so nodes without a known key get no
    # link at all. Optional box-config key node_link_url: "" / false = links
    # off, {key} is the template placeholder, absent = the map default.
    url = _BOX.get("node_link_url", "https://map.meshcore.io/?public_key={key}")
    if url is False or url == "":
        return ""
    if not isinstance(url, str):
        url = "https://map.meshcore.io/?public_key={key}"
    return url.replace("{key}", full)


KEY_MAP = load_key_map(KEY_MAP_FILE)


def load_nodes_ever():
    try:
        with open(NODES_EVER_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return {str(k).upper(): v for k, v in data.items()}
    except (OSError, ValueError) as e:
        log(f"warning: no valid nodes-ever state at {NODES_EVER_FILE} ({e})")
    return {}


def update_nodes_ever(rows, now_utc):
    """Merge this run's deduplicated rows into the all-nodes-ever state file."""
    state = load_nodes_ever()
    for key, age, snr in rows:
        db = round(snr / 4, 2)
        seen_iso = datetime.fromtimestamp(now_utc.timestamp() - age, timezone.utc).strftime(
            "%Y-%m-%d %H:%M:%S UTC")
        e = state.get(key)
        if e is None:
            state[key] = {"first": seen_iso, "last": seen_iso, "sightings": 1,
                          "best_db": db, "worst_db": db, "snr_db": db}
        else:
            # fixed-width UTC strings compare chronologically as plain text
            e["last"] = max(e.get("last", ""), seen_iso)
            e["sightings"] = int(e.get("sightings", 0)) + 1
            e["best_db"] = round(max(float(e.get("best_db", db)), db), 2)
            e["worst_db"] = round(min(float(e.get("worst_db", db)), db), 2)
            # F46: SNR of the most recent sighting — the "Last SNR" column can
            # fill every row, not only rows heard in this very run. Guard against
            # a late-served older row overwriting a newer stored value.
            if seen_iso >= e.get("last", ""):
                e["snr_db"] = db
    try:
        with open(NODES_EVER_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2, sort_keys=True)
            f.write("\n")
    except OSError as e:
        log(f"warning: could not write {NODES_EVER_FILE}: {e}")
    return state


def load_meshcom_ever():
    try:
        with open(MESHCOM_EVER_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return {str(k).upper(): v for k, v in data.items()}
    except (OSError, ValueError) as e:
        log(f"warning: no valid meshcom-ever state at {MESHCOM_EVER_FILE} ({e})")
    return {}


def update_meshcom_ever(mh_rows, now_utc):
    """F32: merge this run's --mheard rows into the all-stations-ever state.

    The device forgets after 12 h (window=720min) and on every reboot; the
    dashboard keeps first/last sighting, sightings count and best/worst SNR
    indefinitely — the same idea as nodes-ever.json on the MeshCore side.
    """
    state = load_meshcom_ever()
    for r in mh_rows:
        key = str(r.get("call", "")).upper()
        if not key:
            continue
        try:
            db = round(float(r.get("snr_db", 0.0)), 2)
            age_s = max(0, int(r.get("age_s", 0)))
        except (TypeError, ValueError):
            continue
        seen_iso = datetime.fromtimestamp(now_utc.timestamp() - age_s,
                                          timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        e = state.get(key)
        if e is None:
            state[key] = {"first": seen_iso, "last": seen_iso, "sightings": 1,
                          "best_db": db, "worst_db": db, "gw": r.get("gw", "N"),
                          "snr_db": db}
            continue
        # F46: "last SNR" = value of the newest hearing only. seen_new must be
        # decided BEFORE e["last"] moves on; the same heard event is re-served
        # every run (skip below) and its snr_db is exactly that event's value.
        seen_new = seen_iso >= e.get("last", "")
        if seen_new:
            e["snr_db"] = db
        if e.get("last") == seen_iso:
            continue                     # same heard event re-served every run
        else:
            e["last"] = max(e.get("last", ""), seen_iso)
            e["sightings"] = int(e.get("sightings", 0)) + 1
            e["best_db"] = round(max(float(e.get("best_db", db)), db), 2)
            e["worst_db"] = round(min(float(e.get("worst_db", db)), db), 2)
            if r.get("gw") == "Y":
                e["gw"] = "Y"
    try:
        with open(MESHCOM_EVER_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2, sort_keys=True)
            f.write("\n")
    except OSError as e:
        log(f"warning: could not write {MESHCOM_EVER_FILE}: {e}")
    return state


def ensure_state_dir():
    if not os.path.isdir(STATE_DIR):
        try:
            os.makedirs(STATE_DIR, exist_ok=True)
        except OSError as e:
            log(f"warning: cannot create {STATE_DIR}: {e} (nodes-ever history stays empty)")


def read_sysfile(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def boot_time_utc(now_utc, uptime_file="/proc/uptime", stat_file="/proc/stat"):
    """System boot time as an aware UTC datetime (F18 "Started" line).

    Derived from the wall clock minus /proc/uptime seconds, so it carries exactly
    the same pre-NTP cold-boot skew as every other timestamp on this page (no RTC
    on this Pi); NTP corrects both within ~40 s of boot. Falls back to /proc/stat
    btime; None when neither is readable (the Started line is then omitted)."""
    text = read_sysfile(uptime_file)
    try:
        up_s = float(text.split()[0])
    except (ValueError, IndexError):
        pass
    else:
        return now_utc - timedelta(seconds=up_s)
    for line in read_sysfile(stat_file).splitlines():
        if line.startswith("btime "):
            try:
                return datetime.fromtimestamp(int(line.split()[1]), tz=timezone.utc)
            except (ValueError, IndexError, OSError):
                break
    return None


def uptime_seconds(uptime_file="/proc/uptime"):
    """F39: seconds since this boot, or None. A monotonic reading — unlike the
    wall clock of this RTC-less box it is trustworthy in the first minutes after
    a boot, which is what the F39 boot guard measures."""
    try:
        return int(float(read_sysfile(uptime_file).split()[0]))
    except (ValueError, IndexError, AttributeError):
        return None


USB_PATH_SEG_RE = re.compile(r"^\d+-[\d.-]+$")

# F34: ESP32-S2/S3/C3 with native USB (USB-Serial/JTAG) expose the chip MAC as
# the USB serial string, e.g. "44:1B:F6:00:00:01". Bridge chips (CP210x,
# CH9102...) expose their own chip serial instead - shown, but never a MAC.
USB_MAC_RE = re.compile(r"^[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}$|^[0-9A-Fa-f]{12}$")


def usb_os_info(port):
    """OS-level USB identity of a tty device from /sys (no serial traffic)."""
    info = {"product": "-", "vid_pid": "-", "usb_path": "-", "serial": "-"}
    link = os.path.realpath(os.path.join("/sys/class/tty", os.path.basename(port)))
    for part in reversed(link.split("/")):
        if USB_PATH_SEG_RE.match(part):          # e.g. 1-1.2 (bus-port chain)
            info["usb_path"] = part
            break
    d = link
    for _ in range(6):                           # walk up to the USB device dir
        if os.path.isfile(os.path.join(d, "idVendor")):
            vid, pid = read_sysfile(os.path.join(d, "idVendor")), read_sysfile(os.path.join(d, "idProduct"))
            prod = read_sysfile(os.path.join(d, "product"))
            ser = read_sysfile(os.path.join(d, "serial"))
            if vid and pid:
                info["vid_pid"] = f"{vid}:{pid}"
            if prod:
                info["product"] = prod
            if ser:
                info["serial"] = ser.strip().upper()
            break
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return info


def parse_neighbor_entries(text):
    entries = []
    for m in LINE_RE.finditer(text):
        key, age, snr = m.group(1).upper(), int(m.group(2)), int(m.group(3))
        entries.append((key, age, snr))
    return entries


# F32: MeshCom 4.40a answers --mheard with one key=value line per heard
# station, e.g.
#   [MH] call=DK0MAV-12 2026.11.23 18:28:52 typ=TXT hw=HELTEC_V3 mod=8/8
#        rssi=-79dBm snr=11dB dist=4.7km ncnt=2 age=1min hm=7dB role=R ex=0
#        nb=2 gw=Y lat=N52.311 lon=E010.213 alt=103m
# Header line is "[MH] window=720min rows=N" (no call= -> naturally skipped).
# Older firmware answers with an ASCII table or an error: parse simply yields
# [] and the table shows only what our own ever-state already knows.
MH_LINE_RE = re.compile(r"^\[MH\]\s+call=(\S+)(.*)$", re.M)
MH_AGE_RE = re.compile(r"\bage=(\d+)(s|min|h)\b")
MH_SNR_RE = re.compile(r"\bsnr=(-?\d+(?:\.\d+)?)dB\b")


def parse_meshcom_mheard(text):
    rows = []
    for m in MH_LINE_RE.finditer(text or ""):
        call, rest = m.group(1).strip().upper(), m.group(2)
        ms = MH_SNR_RE.search(rest)
        if not ms:
            continue
        ma = MH_AGE_RE.search(rest)
        age_s = 0
        if ma:
            age_s = int(ma.group(1)) * {"s": 1, "min": 60, "h": 3600}[ma.group(2)]
        rows.append({"call": call, "age_s": age_s, "snr_db": float(ms.group(1)),
                     "gw": "Y" if re.search(r"\bgw=Y\b", rest) else "N"})
    return rows


def read_response(ser, timeout_s=4.0):
    """Read until QUIET_MS of silence or total timeout; return decoded text."""
    buf = b""
    start = time.monotonic()
    last_change = start
    while True:
        now = time.monotonic()
        if (now - start) * 1000 > timeout_s * 1000:
            break
        n = ser.in_waiting
        if n:
            buf += ser.read(n)
            last_change = now
        elif buf and (now - last_change) * 1000 >= QUIET_MS:
            break                        # response complete (quiet for QUIET_MS)
        else:
            time.sleep(0.05)
    return buf.decode("utf-8", errors="replace")


# F49: MeshCom 4.40a answers --wifistat with three `;`-separated [WIFI] lines
# (`[WIFI];stat;up;rssi;-53;...` plus a detail line that is NOT pair-aligned with
# the first). Fields are therefore pulled per key, never by splitting whole lines
# into pairs; junk self-heals (missing key = absent = "unknown", pattern F32).
# Deliberately parsed: state, signal, SSID, IP, channel, disconnect time — the
# chip's console can also say things this page must never carry (see plan F49).
WIFI_STAT_RE = re.compile(r"\[WIFI\];stat;(up|down|connecting|scanning|noconfig)\b")
WIFI_INT_RES = {
    "rssi": re.compile(r";rssi;(-?\d+)\b"),
    "chan": re.compile(r";chan;(\d+)\b"),
    "last_disc_ms": re.compile(r";last_disc_ms;(\d+)\b"),
}
WIFI_STR_RES = {
    "ssid": re.compile(r";ssid;(.+?)(?:;[A-Za-z_][A-Za-z_0-9]*;|$)"),
    "localip": re.compile(r";localip;([0-9.]+)\b"),
}


def parse_meshcom_wifistat(text):
    """F49: parse a --wifistat reply -> dict (possibly with holes) or None when
    no [WIFI] line came at all. None renders as "unknown" — never a guess."""
    lines = [ln for ln in str(text or "").splitlines() if "[WIFI]" in ln]
    if not lines:
        return None
    blob = "\n".join(lines)
    out = {}
    m = WIFI_STAT_RE.search(blob)
    if m:
        out["stat"] = m.group(1)
    for key, rx in WIFI_INT_RES.items():
        m = rx.search(blob)
        if m:
            out[key] = int(m.group(1))
    for key, rx in WIFI_STR_RES.items():
        m = rx.search(blob)
        if m and m.group(1).strip():
            out[key] = m.group(1).strip()
    return out


def send_cmd(ser, cmd, timeout_s=4.0):
    """Send one CLI command and return its raw reply text."""
    ser.reset_input_buffer()
    ser.write(cmd.encode("ascii") + b"\r")
    return read_response(ser, timeout_s)


CORE_VER_RE = re.compile(r"(v[\d][\w.\-]*)\s*\(Build:\s*([^)\r\n]+)")
MESHCOM_INFO_RE = re.compile(r"MeshCom\s+([\w.]+)\s*\(build:\s*([^)]+)")
MESHCOM_CALL_RE = re.compile(r"Call:\s*<([^>]*)>")
MESHCOM_NAME_RE = re.compile(r"\.\.\.NAME:\s*([^\r\n]+)")
MESHCOM_UPTIME_RE = re.compile(r"\.\.\.TIME\s+(\d+)\s+ms")
MESHCOM_DATE_RE = re.compile(
    r"\.\.\.DATE:\s*(\d{4})\.(\d{2})\.(\d{2})\s+(\d{1,2}):(\d{2}):(\d{2})")
MESHCOM_UTCOFF_RE = re.compile(r"UTC-OFF\s+([+-]?\d+(?:\.\d+)?)")

# MeshCore "clock" reply, e.g. "  -> 11:48 - 15/5/2024 UTC" (minute precision)
CLOCK_RE = re.compile(r"->\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2})/(\d{1,2})/(\d{4})\s+UTC")


def parse_clock_reply(raw):
    """Parse a MeshCore 'clock' reply into an aware UTC datetime (seconds = 0)."""
    m = CLOCK_RE.search(raw)
    if not m:
        return None
    h, mi, d, mo, y = (int(g) for g in m.groups())
    try:
        return datetime(y, mo, d, h, mi, tzinfo=timezone.utc)
    except ValueError:
        return None


def system_ntp_status():
    """System clock/NTP state from timedatectl, for the page's Clock & NTP section."""
    info = {"tz": "-", "ntp": "-", "synced": "-"}
    try:
        out = subprocess.run(["timedatectl"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return info
    for line in out.splitlines():
        s = line.strip()
        if s.startswith("Time zone:"):
            info["tz"] = s.split(":", 1)[1].strip()
        elif s.startswith("NTP service:"):
            info["ntp"] = s.split(":", 1)[1].strip()
        # older systemd prints "Time synchronized:", newer ones "System clock synchronized:"
        elif s.startswith("System clock synchronized:") or s.startswith("Time synchronized:"):
            info["synced"] = s.split(":", 1)[1].strip()
    return info


def probe_port(port, serial_mod, now_utc=None, manual=None):
    """One per-port probe: classify role + collect details + neighbor entries.

    manual: optional F24 request {"target": port, "epoch": int} to push this
    visitor's clock to this device (applied only when target == port).
    """
    if now_utc is None:
        now_utc = datetime.now(timezone.utc)
    res = dict(usb_os_info(port))
    res.update({"port": port, "role": "unknown", "ok": False, "rows": [],
                "mh_rows": [], "details": "-"})

    lock_fd = os.open(lock_file_for(port), os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        res["details"] = "- (busy)"
        return res

    ser = None
    try:
        ser = serial_mod.Serial(port, BAUD, timeout=0.2)
        time.sleep(0.4)                      # let the serial line settle
        ser.reset_input_buffer()
        ser.write(b"\r\n")                   # wake the console
        time.sleep(0.6)

        raw_nb = send_cmd(ser, "neighbors", 5.0)
        entries = parse_neighbor_entries(raw_nb)
        if entries or "-none-" in raw_nb:    # MeshCore repeater answered
            res["role"] = "meshcore"
            res["ok"] = True
            res["rows"] = entries
            bits = []
            mname = re.search(r"\->\s*>\s*([^\r\n]+)", send_cmd(ser, "get name"))
            if mname:
                bits.append(mname.group(1).strip())
            mver = CORE_VER_RE.search(send_cmd(ser, "ver"))
            if mver:
                bits.append(f"{mver.group(1)} (Build: {mver.group(2)})")
            res["details"] = htmllib.escape(" \u00b7 ".join(bits)) if bits else "-"

            # F8: device clock check. Reply has minute precision, so the delta is
            # approximate (+/- 60 s). A lag beyond CLOCK_SYNC_LAG_S gets fixed by
            # sending "time <epoch>"; a device running ahead only gets a hint on the
            # page (the MeshCore console accepts forward moves only).
            dev_dt = parse_clock_reply(send_cmd(ser, "clock"))
            want_epoch = manual["epoch"] if manual and manual["target"] == port else None
            if want_epoch is not None:
                # F24 manual sync: push the visitor's epoch, then re-read the clock
                # to verify. The automatic lag sync is skipped this run — the
                # requested time may deliberately differ from the Pi's.
                send_cmd(ser, f"time {want_epoch}")
                dev_dt = parse_clock_reply(send_cmd(ser, "clock")) or dev_dt
            if dev_dt is not None:
                lag_s = int((now_utc - dev_dt).total_seconds())
                synced = False
                if want_epoch is None and lag_s > CLOCK_SYNC_LAG_S:
                    send_cmd(ser, f"time {int(now_utc.timestamp())}")
                    synced = True
                res["clock"] = {"device": dev_dt.strftime("%Y-%m-%d %H:%M UTC"),
                                "lag_s": lag_s, "synced": synced}
                if want_epoch is not None:
                    vd = int(dev_dt.timestamp()) - want_epoch
                    res["clock"]["manual"] = {"verify_delta_s": vd, "ok": abs(vd) <= 90}
            elif want_epoch is not None:
                log(f"manual sync on {port}: sent, but no clock reply to verify")
        else:                                # not a repeater -> try MeshCom info block
            raw_info = send_cmd(ser, "--info", 5.0)
            mi = MESHCOM_INFO_RE.search(raw_info)
            if mi:
                res["role"] = "meshcom"
                res["ok"] = True
                bits = [f"MeshCom {mi.group(1)} (build: {mi.group(2)})"]
                ident = []
                mc, mn = MESHCOM_CALL_RE.search(raw_info), MESHCOM_NAME_RE.search(raw_info)
                if mc and mc.group(1).strip():
                    ident.append(mc.group(1).strip())
                if mn and mn.group(1).strip():
                    ident.append(f"\u201c{mn.group(1).strip()}\u201d")
                if ident:
                    bits.append(" ".join(ident))
                mu = MESHCOM_UPTIME_RE.search(raw_info)
                if mu:
                    bits.append(f"up {humanize_secs(int(mu.group(1)) // 1000)}")
                res["details"] = htmllib.escape(" \u00b7 ".join(bits))

                # Device clock: --pos reports local time, subtract the configured
                # offset to get UTC. The unit self-syncs its RTC via NTP, so we only
                # report a delta (F24 adds the manual per-row set button).
                off = MESHCOM_UTCOFF_RE.search(raw_info)
                md = MESHCOM_DATE_RE.search(send_cmd(ser, "--pos", 5.0))
                want_epoch = manual["epoch"] if manual and manual["target"] == port else None
                if off and md:
                    y, mo, d, hh, mi_, ss = (int(g) for g in md.groups())
                    try:
                        dev_utc = (datetime(y, mo, d, hh, mi_, ss)
                                   - timedelta(hours=float(off.group(1)))).replace(
                                       tzinfo=timezone.utc)
                    except ValueError:
                        dev_utc = None
                    if dev_utc is not None:
                        res["clock"] = {"device": dev_utc.strftime("%Y-%m-%d %H:%M:%S UTC"),
                                        "lag_s": int((now_utc - dev_utc).total_seconds()),
                                        "synced": False}
                        if want_epoch is not None:
                            # F24 manual sync. The MeshCom CLI wants LOCAL time
                            # (local = UTC + UTC-OFF, same convention --pos shows).
                            loc = (datetime.fromtimestamp(want_epoch, timezone.utc)
                                   + timedelta(hours=float(off.group(1))))
                            send_cmd(ser, f"--settime {loc:%Y.%m.%d %H:%M:%S}")
                            md2 = MESHCOM_DATE_RE.search(send_cmd(ser, "--pos", 5.0))
                            set_utc = None
                            if md2:
                                try:
                                    set_utc = (datetime(*(int(g) for g in md2.groups()))
                                               - timedelta(hours=float(off.group(1)))
                                               ).replace(tzinfo=timezone.utc)
                                except ValueError:
                                    set_utc = None
                            vd = (int(set_utc.timestamp()) - want_epoch
                                  if set_utc is not None else None)
                            res["clock"]["manual"] = {"verify_delta_s": vd,
                                                      "ok": vd is not None and abs(vd) <= 10}
                            if set_utc is not None:
                                res["clock"]["device"] = set_utc.strftime(
                                    "%Y-%m-%d %H:%M:%S UTC")
                                res["clock"]["lag_s"] = int(
                                    (now_utc - set_utc).total_seconds())
                    elif want_epoch is not None:
                        log(f"manual sync on {port}: cannot read --pos clock, "
                            "--settime skipped")

                # F32: heard-stations list for the MeshCom Neighbors table
                # (12 h device window; we keep our own all-time state).
                res["mh_rows"] = parse_meshcom_mheard(send_cmd(ser, "--mheard", 8.0))

                # F49: the ESP32 is itself a WLAN client — its link state, SSID,
                # IP and signal belong on the page. Read-only query inside the
                # same flock window (~1.5 s); the engine NEVER touches the chip's
                # WLAN configuration (test-f49 scans for the forbidden words).
                res["wlan"] = parse_meshcom_wifistat(send_cmd(ser, "--wifistat", 6.0))
                if res["wlan"] is not None and mu:
                    # "down since ~" needs the device uptime as the reference
                    # clock: last_disc_ms is measured from the chip's boot.
                    res["wlan"]["uptime_s"] = int(mu.group(1)) // 1000
            else:
                res["details"] = "- (unrecognized reply)"
    except Exception as e:                   # USB glitch / device vanished mid-probe
        if res["role"] == "unknown":
            res["details"] = htmllib.escape(f"probe error: {e}")
    finally:
        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)
    return res


ROLE_LABEL = {"meshcore": "MeshCore repeater", "meshcom": "MeshCom"}


def serial_cell_html(info):
    """F34: Serial/MAC cell. Native-USB ESPs (USB-Serial/JTAG) expose the chip
    MAC as the USB serial string; bridge chips expose their own chip serial."""
    ser = str(info.get("serial") or "-")
    if ser == "-":
        return '<td title="no USB serial string exposed">-</td>'
    if USB_MAC_RE.match(ser):
        if len(ser) == 12:
            ser = ":".join(ser[i:i + 2] for i in range(0, 12, 2)).upper()
        return ('<td title="MAC address (chip MAC, exposed as USB serial string '
                f'by native USB-Serial/JTAG)">{htmllib.escape(ser)}</td>')
    return ('<td title="USB serial string of the bridge chip (the ESP behind it '
            f'exposes no MAC over USB)">{htmllib.escape(ser)}</td>')


def render_usb_html(infos):
    trs = []
    for i, p in enumerate(infos):
        role = ROLE_LABEL.get(p["role"], "?")
        if p.get("stale"):
            role += " (stale)"
        trs.append(
            f'<tr data-order="{i}">'
            f'<td>{p["port"]}</td>'
            f'<td>{htmllib.escape(p["product"])}</td>'
            f"{serial_cell_html(p)}"
            f'<td>{htmllib.escape(p["usb_path"])}</td>'
            f'<td data-sort="{ROLE_LABEL.get(p["role"], "?")}">{role}</td>'
            f'<td>{p["details"]}</td></tr>')
    return ('<table class="sortable" id="tbl-usb"><thead><tr>'
            '<th>Port</th><th>USB device</th><th>Serial / MAC</th><th>USB path</th>'
            f'<th>System</th><th>Details</th></tr></thead><tbody>{"".join(trs)}</tbody></table>')


def load_ports_state():
    try:
        with open(PORTS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("ports"), dict):
            return data
    except (OSError, ValueError) as e:
        log(f"warning: no valid port state at {PORTS_FILE} ({e})")
    return {"updated": "", "ports": {}}


def save_ports_state(state):
    try:
        with open(PORTS_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2, sort_keys=True)
            f.write("\n")
    except OSError as e:
        log(f"warning: could not write {PORTS_FILE}: {e}")


def apply_port_persistence(infos, now_utc):
    """Merge live classification with the persisted role mapping (ports.json).

    - a port that answered is classified from its live reply; a differing saved
      role counts as a detected USB swap and is logged + overwritten.
    - an unresponsive port falls back to its saved role and gets flagged stale.
    """
    prev = load_ports_state()
    prev_ports = prev.get("ports", {})
    now_iso = now_utc.strftime("%Y-%m-%d %H:%M:%S UTC")
    new_ports = {}
    for p in infos:
        port, base = p["port"], os.path.basename(p["port"])
        saved = prev_ports.get(port) or {}
        if p["role"] != "unknown":
            if saved.get("role") and saved["role"] != p["role"]:
                log(f"port role changed on {base}: was {saved['role']}, now {p['role']} (swap?)")
            new_ports[port] = {"role": p["role"], "usb_path": p["usb_path"]}
        elif saved.get("role") in ("meshcore", "meshcom"):
            p["role"] = saved["role"]
            p["ok"] = False
            p["stale"] = True
            p["details"] += f' &mdash; stale (last confirmed {prev.get("updated") or "?"})'
            new_ports[port] = {"role": saved["role"], "usb_path": saved.get("usb_path", "-")}
        else:
            p["stale"] = False
    state = {"updated": now_iso, "ports": new_ports}
    save_ports_state(state)
    return state


def load_manual_sync_request():
    """F24: consume the one-shot manual time-sync marker written by mesh-time-sync.py.

    Returns {"target": "/dev/ttyUSBx", "epoch": int} or None. The marker file is
    always deleted here (processed, stale or malformed — never retried forever);
    shape/range checks mirror the service side as defense in depth.
    """
    try:
        with open(SETTIME_REQUEST, "r", encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        log(f"warning: unreadable manual-sync request at {SETTIME_REQUEST}: {e}")
        try:
            os.remove(SETTIME_REQUEST)
        except OSError:
            pass
        return None
    try:
        os.remove(SETTIME_REQUEST)
    except OSError as e:
        log(f"warning: could not remove {SETTIME_REQUEST}: {e}")
    target, epoch = data.get("target"), data.get("epoch")
    if (not isinstance(target, str) or not re.fullmatch(r"/dev/tty(?:USB|ACM)\d+", target)
            or not isinstance(epoch, int) or isinstance(epoch, bool)
            or not (10 ** 8 < epoch < 4 * 10 ** 9)):
        log(f"manual-sync request discarded: bad shape {str(data)[:120]}")
        return None
    age = int(time.time()) - int(data.get("requested") or 0)
    if age > SETTIME_MAX_AGE_S or age < -60:
        log(f"manual-sync request for {target} discarded: {age} s old")
        return None
    log(f"manual time sync requested for {target} (epoch {epoch}, age {age} s)")
    return {"target": target, "epoch": epoch}


def clock_status_text(c, role):
    m = c.get("manual")
    if m:
        vd = m.get("verify_delta_s")
        if vd is None:
            return "manual sync sent \u2014 no verification reply, check the next update"
        if m.get("ok"):
            return f"manual sync verified (\u0394 to requested time {vd:+d} s)"
        return (f"manual sync sent, device still {humanize_secs(abs(vd))} off the "
                "requested time")
    if c["synced"]:
        return f"auto-synced this run (was {humanize_secs(c['lag_s'])} behind)"
    if c["lag_s"] < 0:
        return (f"running ahead by {humanize_secs(-c['lag_s'])}; Pi should win, "
                "check the device manually")
    if role == "meshcom" and c["lag_s"] > CLOCK_SYNC_LAG_S:
        # MeshCom keeps its own RTC via NTP; we do not overwrite it automatically.
        return (f"{humanize_secs(c['lag_s'])} behind; self-syncs via NTP, use the "
                "button to set it from your device if this persists")
    return "ok"


# F24: one manual-sync button per Clock & NTP row (render_clock_section emits the
# .tbtn buttons); this delegated handler POSTs browser epoch + row target.
MANUAL_SYNC_JS = """
<script>
(function () {
    var tbl = document.getElementById('tbl-clock');
    if (!tbl) return;
    tbl.addEventListener('click', function (ev) {
        var btn = ev.target.closest ? ev.target.closest('button.tbtn') : null;
        if (!btn) return;
        var res = btn.parentNode.querySelector('.tresult');
        var epoch = Math.floor(Date.now() / 1000);   // seconds — timezone-agnostic by definition
        var target = btn.getAttribute('data-target') || '';
        var what = target || 'raspi-mesh system time';
        if (!confirm('Set ' + what + ' to\\n' + new Date(epoch * 1000).toUTCString()
                     + '\\n\\nUses THIS device\\'s clock (manual sync; NTP stays preferred).')) return;
        res.textContent = 'sending\\u2026';
        var body = {epoch: epoch};
        if (target) body.target = target;
        fetch('/settime', {method: 'POST', headers: {'Content-Type': 'application/json'},
                           body: JSON.stringify(body)})
          .then(function (r) { return r.json(); })
          .then(function (d) {
              if (!d.ok) { res.textContent = 'error: ' + (d.error || 'unknown'); return; }
              res.textContent = d.queued
                  ? 'queued \\u2014 runs with the next update (\\u2248 1 min)'
                  : 'ok \\u2014 Pi now reads ' + d.now_utc;
          })
          .catch(function (e) { res.textContent = 'error: ' + e; });
    });
})();
</script>"""


def render_clock_section(infos, ntp, now_utc):
    """All clocks in one sortable table (F24).

    Row order: the Pi system clock (pinned to the top at every sort), then one
    row per device clock, then the visitor's own "local device time" last. Every
    settable row carries its own manual-sync button; the local row has none —
    its clock IS the source every button sends.
    """
    synced = str(ntp.get("synced", "-")).lower()
    ntp_svc = str(ntp.get("ntp", "-")).lower()
    if synced == "yes":
        pi_status = '<span style="color:#7f7">NTP synchronized</span>'
    elif ntp_svc == "active":
        pi_status = ('<span style="color:#fd5" '
                     'title="NTP service runs but the clock is not locked yet">'
                     'not yet synchronized (NTP active)</span>')
    else:
        pi_status = '<span style="color:#f95">NTP service not active</span>'

    def set_btn(target, title):
        # F50: writing a clock is an admin action — the button (and with it the
        # whole manual-sync column) is absent from the public page.
        return admin_only(
            f'<button type="button" class="tbtn" data-target="{target}" '
            f'title="{title}">set from your device</button>'
            '<span class="tresult"></span>')

    now_txt = now_utc.strftime("%Y-%m-%d %H:%M:%S UTC")
    trs = []
    # F13/F24: dedicated system-clock row, pinned first at every sort order.
    pi_title = ("Set the raspi-mesh system clock to THIS device's current time "
                "(UTC). Fallback for when NTP is unavailable.")
    trs.append(
        '<tr data-order="0" data-pin="top">'
        "<td>raspi-mesh (system)</td>"
        f'<td data-sort="{now_txt}">{now_txt}</td>'
        '<td class="num" title="reference clock (all &Delta; measured against this)">&mdash;</td>'
        f"<td>{pi_status}</td>"
        f"<td>{set_btn('', pi_title)}</td></tr>")
    for i, p in enumerate(x for x in infos or [] if x.get("clock")):
        c = p["clock"]
        if c["lag_s"] == 0:
            delta = "0s"
        else:
            sign = "+" if c["lag_s"] > 0 else "-"
            delta = f"{sign}{humanize_secs(abs(c['lag_s']))}"
        role_lbl = ROLE_LABEL.get(p["role"], p["role"])
        port_title = (f'Set {p["port"]} ({role_lbl}) to THIS device&#39;s current '
                      "time (UTC). Runs with the next update; the verification "
                      "result shows here.")
        trs.append(
            f'<tr data-order="{i + 1}">'
            f"<td>{p['port']}</td>"
            f'<td data-sort="{c["device"]}">{c["device"]}</td>'
            f'<td class="num" data-sort="{c["lag_s"]}">{delta}</td>'
            f"<td>{htmllib.escape(clock_status_text(c, p['role']))}</td>"
            f"<td>{set_btn(p['port'], port_title)}</td></tr>")
    # F24: the visitor's own clock — source of every manual sync, hence no button;
    # the ticker script keeps it live to the second.
    trs.append(
        '<tr data-order="99">'
        "<td>local device time (this browser)</td>"
        f'<td data-sort="{now_txt}"><span id="local-clock">{now_txt}</span></td>'
        '<td class="num" title="this clock is what the buttons send">&mdash;</td>'
        "<td>reference for the manual sync column</td>"
        "<td>&mdash;</td></tr>")
    table = ('<table class="sortable" id="tbl-clock"><thead><tr>'
             '<th>Port</th><th>Device time (UTC)</th><th class="num">&Delta; vs Pi</th>'
             '<th>Status</th><th>Manual sync</th>'
             f'</tr></thead><tbody>{"".join(trs)}</tbody></table>')
    line = (f"system: time zone {htmllib.escape(ntp.get('tz', '-'))} &middot; "
            f"NTP service: {htmllib.escape(ntp.get('ntp', '-'))} &middot; "
            f"time synchronized: {htmllib.escape(ntp.get('synced', '-'))}")
    return (table + admin_only(MANUAL_SYNC_JS)
            + f'\n<p style="font-size:11px;color:#575">{line}</p>')


# ---------------------------------------------------------------------------
# PiUPS+ / Power section (F11)
#
# Data source is the piupsmonitor daemon's own log, not the I2C bus, so this adds
# zero bus traffic on top of the daemon's ~30-45 reads/s. Log line formats
# (vendor dehapama/piupsmonitor-raspberrypi, LogLevel=debug):
#   2026-10-10 18:50:39 [DEBUG] Primary Power Supply: 1     <- per I2C status read
#   2026-10-10 18:50:39 [DEBUG] U_Bat: 4209 mV              <- once per second
# Timestamps are local wall time without a zone; the box has no RTC, so they are
# converted to UTC with the system's current offset (values used here are seconds
# old, so a DST-boundary error would be at most one year in the making).
# (PIUPS_LOG / PIUPS_TAIL_BYTES / PIUPS_STALE_S moved up to CONFIG.)
# F15 moved the log to the USB stick (ext4, mount /var/log/piupsmonitor-logs); F16 moves
# the LIVE log to tmpfs (/run/piupsmonitor/live.log) so ~800 MB/day of full debug stays in
# RAM. piups-log-relay persists a compact subset to the USB stick for forensics (status on
# change, reading snapshot every 5 s); this engine reads the live log — fresher values and
# no flash reads at all.

PIUPS_STATUS_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) \[\w+\] "
    r"(Primary Power Supply|Secondary Power Supply|Battery Low|"
    r"Button Pressed|Battery Charge|Battery Full): ([01])$")
PIUPS_VOLT_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) \[DEBUG\] "
    r"(U_Bat|I_Rasp|U_USB|U_USV|U_Ext): (-?\d+) (mV|mA)$")

PIUPS_STATUS_KEYS = {
    "Primary Power Supply": "primary",
    "Secondary Power Supply": "secondary",
    "Battery Low": "low",
    "Battery Charge": "charging",
    "Battery Full": "full",
    "Button Pressed": "button",
}

# Daemon's own print order; meanings as established during the 2026-10-10 post-mortem.
PIUPS_VOLT_ORDER = ["U_Bat", "I_Rasp", "U_USB", "U_USV", "U_Ext"]
PIUPS_VOLT_TOOLTIPS = {
    "U_Bat": "battery pack voltage",
    "I_Rasp": "Raspberry Pi current draw",
    "U_USB": "USB rail (name as logged by the daemon)",
    "U_USV": "UPS sense line, looks like a current-sense shunt",
    "U_Ext": "external DC feed into the module (~13 V, not USB 5 V)",
}


def _piups_ts_utc(ts_str, gmtoff_s):
    """Zone-less piupsmonitor timestamp -> aware UTC (None if malformed)."""
    try:
        naive = datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    local = naive.replace(tzinfo=timezone(timedelta(seconds=gmtoff_s)))
    return local.astimezone(timezone.utc)


def read_piups(now_utc):
    """Latest value + timestamp for every field the piupsmonitor debug log traces.

    Returns a dict with per-field status bits (0/1), raw voltage/current values,
    per-field timestamps and how old the newest value is ("stale_s"), or None when
    no matching lines are found at all (file missing, daemon below LogLevel=debug,
    or log just rotated away). A 64 KB tail covers ~5 s of debug output, i.e. at
    least five complete voltage blocks and many status sets.
    """
    try:
        size = os.path.getsize(PIUPS_LOG)
    except OSError:
        return None
    with open(PIUPS_LOG, "rb") as f:
        if size > PIUPS_TAIL_BYTES:
            f.seek(-PIUPS_TAIL_BYTES, os.SEEK_END)
        data = f.read()
    lines = data.decode("utf-8", errors="replace").splitlines()
    if len(lines) and size > PIUPS_TAIL_BYTES:
        lines = lines[1:]                 # first line may be cut at the seek point

    gmtoff_s = int(time.localtime().tm_gmtoff)
    status, volts, ts_fields = {}, {}, {}
    latest = None

    def bump(t):
        nonlocal latest
        if t is not None and (latest is None or t > latest):
            latest = t

    for line in lines:
        m = PIUPS_STATUS_RE.match(line)
        if m:
            t = _piups_ts_utc(m.group(1), gmtoff_s)
            key = PIUPS_STATUS_KEYS[m.group(2)]
            status[key] = int(m.group(3))     # file is append-only: last line wins
            ts_fields[key] = t
            bump(t)
            continue
        m = PIUPS_VOLT_RE.match(line)
        if m:
            t = _piups_ts_utc(m.group(1), gmtoff_s)
            volts[m.group(2)] = int(m.group(3))
            ts_fields[m.group(2)] = (t, m.group(4))
            bump(t)

    if not status and not volts:
        return None
    stale_s = max(0, int((now_utc - latest).total_seconds())) if latest else None
    return {"status": status, "volts": volts, "ts": ts_fields,
            "latest_ts": latest, "stale_s": stale_s}


def render_piups_section(ups):
    """Status line + electrical-values table for the PiUPS+ / Power section."""
    st = ups["status"]

    def on_off(key, warn_when_off=True):
        if st.get(key):
            return '<span style="color:#7f7">ON</span>'
        color = "#f95" if warn_when_off else "#575"
        return f'<span style="color:{color}">OFF</span>'

    bat_word, bat_color = ("&mdash;", "#575")
    for word, color, bit in (("FULL", "#7f7", "full"),
                             ("CHARGING", "#fd5", "charging"),
                             ("LOW", "#f95", "low")):
        if st.get(bit):
            bat_word, bat_color = word, color
            break
    bits = (f'low={st.get("low", "?")} charge={st.get("charging", "?")} '
            f'full={st.get("full", "?")}')
    btn = ('<span style="color:#fd5">PRESSED</span>' if st.get("button")
           else '<span style="color:#575">&mdash;</span>')

    stale_s = ups["stale_s"]
    latest_iso = (ups["latest_ts"].strftime("%Y-%m-%d %H:%M:%S UTC")
                  if ups.get("latest_ts") else "?")
    if stale_s is not None and stale_s > PIUPS_STALE_S:
        age = (f'<span style="color:#f95" title="{htmllib.escape(latest_iso)}">'
               f'stale &mdash; data {humanize_secs(stale_s)} old, daemon down?</span>')
    else:
        age = (f'<span style="color:#575" title="{htmllib.escape(latest_iso)}">'
               f'data {humanize_secs(0 if stale_s is None else stale_s)} old</span>')

    status_line = (f'Primary power: {on_off("primary")} &middot; '
                   f'Secondary: {on_off("secondary", warn_when_off=False)} &middot; '
                   f'Battery: <span style="color:{bat_color}">{bat_word}</span> '
                   f'<span style="color:#575">({bits})</span> &middot; '
                   f'Button: {btn} &nbsp;&middot;&nbsp; {age}')

    trs = []
    for i, field in enumerate(PIUPS_VOLT_ORDER):
        if field not in ups["volts"]:
            trs.append(f'<tr data-order="{i}"><td class="key">{field}</td>'
                       '<td class="num">-</td><td>-</td></tr>')
            continue
        value = ups["volts"][field]
        t, unit = ups["ts"].get(field, (None, ""))
        extra = f' <span style="color:#575">({value / 1000:.3f} V)</span>' if unit == "mV" else ""
        shown = t.strftime("%Y-%m-%d %H:%M:%S") if t else "-"
        title = t.strftime("%Y-%m-%d %H:%M:%S UTC") if t else "no timestamp parsed"
        trs.append(
            f'<tr data-order="{i}">'
            f'<td class="key" data-sort="{field}" '
            f'title="{htmllib.escape(PIUPS_VOLT_TOOLTIPS[field])}">{field}</td>'
            f'<td class="num" data-sort="{value}">{value} {unit}{extra}</td>'
            f'<td title="{title}" data-sort="{int(t.timestamp()) if t else 0}">{shown}</td></tr>')

    table = ('<table class="sortable" id="tbl-piups"><thead><tr>'
             '<th>Reading</th><th class="num">Value</th>'
             f'<th>Last update (UTC)</th></tr></thead><tbody>{"".join(trs)}</tbody></table>')

    note = ('source: /run/piupsmonitor/live.log (LogLevel=debug in RAM &mdash; status flags per I&sup2;C '
            'read, voltages once per second) &middot; forensic copy on the USB stick at 5&nbsp;s cadence '
            '(/var/log/piupsmonitor-logs) &middot; U_Ext is the ~13 V DC feed into the module, not USB '
            '5&nbsp;V; U_USV looks like a current-sense shunt')
    return (f'<p style="margin:0 0 6px;font-size:12px">{status_line}</p>\n'
            + table
            + f'\n<p style="font-size:11px;color:#575;margin:4px 0 0">{note}</p>')


# ---------------------------------------------------------------------------
# USB device watchdog (F12)
#
# Physical presence tracking for every "meaningful" USB peripheral - the CP210x
# UART bridges and the storage stick(s). Source of truth is /sys/bus/usb/devices
# (no serial traffic, no kernel or udev changes). Every cron minute the current
# devices are enumerated; per-device state (ONLINE/OFFLINE + transition time +
# last confirmed observation) persists in usb-state.json across runs and reboots.
# A plug/unplug therefore flips status within one cron minute even when nothing
# else on the page changes - which is exactly what an unattended box needs: a
# permanently attached stick that is missing after a reboot shows up OFFLINE at
# once. Display only for now; no commands fire on transitions (later step).

_USB_DEV_NAME_RE = re.compile(r"^\d+-\d+(\.\d+)*$")


def _read_sys(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return ""


def _usb_dir_of(resolved):
    """Name of the nearest USB device directory (e.g. "1-1.2") above a resolved sysfs path."""
    p = resolved.rstrip("/")
    for _ in range(40):
        name = os.path.basename(p)
        if _USB_DEV_NAME_RE.match(name):
            return name
        parent = os.path.dirname(p)
        if not parent or parent == p:
            break
        p = parent
    return None


def _tty_to_usb(tty_glob=None):
    """Map USB device dir name -> sorted list of the tty names it provides.

    Resolves through /sys/class/tty (kernel-guaranteed symlinks into the device
    tree), not /dev: on this kernel devtmpfs creates plain character nodes in
    /dev, so realpath("/dev/ttyUSB0") would just return itself.
    """
    mapping = {}
    for dev in glob.glob(tty_glob or TTY_SYS_GLOB):
        try:
            resolved = os.path.realpath(dev)
        except OSError:
            continue
        usb_name = _usb_dir_of(resolved)
        if usb_name:
            mapping.setdefault(usb_name, []).append(os.path.basename(dev))
    return {k: sorted(v) for k, v in mapping.items()}


def _block_to_usb(block_dir="/sys/block"):
    """Map USB device dir name -> sorted list of block devices (sd*) it owns."""
    mapping = {}
    try:
        entries = os.listdir(block_dir)
    except OSError:
        return mapping
    for b in sorted(entries):
        if not b.startswith("sd"):
            continue                      # mmcblk/zram are internal or virtual
        target = os.path.join(block_dir, b, "device")
        try:
            resolved = os.path.realpath(target)
        except OSError:
            continue
        usb_name = _usb_dir_of(resolved)
        if usb_name:
            mapping.setdefault(usb_name, []).append(b)
    return {k: sorted(v) for k, v in mapping.items()}


def mount_points_for(devname, mounts_text):
    """Mount points of /dev/<devname> or any of its partitions (from /proc/mounts text)."""
    pts = set()
    for line in mounts_text.splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        base = os.path.basename(parts[0])
        rest = base[len(devname):] if base.startswith(devname) else ""
        # partitions are named <dev>1, <dev>2 (sd/hd) or <dev>p1, <dev>p2 (mmcblk/nvme)
        if base == devname or rest.isdigit() or (rest[:1] == "p" and rest[1:].isdigit()):
            pts.add(parts[1])
    return sorted(pts)


def _human_bytes(n):
    v = float(n)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if v < 1024 or unit == "GiB":
            break
        v /= 1024
    return f"{int(v)} {unit}" if unit == "B" else f"{v:.1f} {unit}"


# Persistent physical storage as exposed in /sys/block: USB/SCSI sticks (sd*),
# legacy IDE (hd*), SD cards/eMMC incl. the boot card (mmcblk*), NVMe. Virtual or
# mapped devices (zram, loop, ram, dm-*, nbd) do not match and stay out of the table.
PHYSICAL_DISK_RE = re.compile(r"^(?:sd[a-z]+|hd[a-z]+|mmcblk\d+|nvme\d+n\d+)$")


def storage_info(block_dir="/sys/block", mounts_file="/proc/mounts"):
    """All persistent physical storage disks with total size and df-style usage (F19).

    Total size comes from /sys/block/<dev>/size (512-byte sectors). Used/Available
    are summed over all mounted partitions of the disk via os.statvfs on each mount
    point, using df semantics: used = (blocks - bfree) * frsize, avail = bavail *
    frsize, pct = used / (used + avail) * 100. A disk without any readable mount
    gets None stats (rendered as "-")."""
    mounts_text = _read_sys(mounts_file)
    disks = []
    try:
        entries = sorted(os.listdir(block_dir))
    except OSError:
        return disks
    for dev in entries:
        if not PHYSICAL_DISK_RE.match(dev):
            continue                      # zram/loop/ram/dm-* etc. are virtual or mapped
        size_raw = _read_sys(os.path.join(block_dir, dev, "size"))
        total_bytes = int(size_raw) * 512 if size_raw.isdigit() else None
        mounts = mount_points_for(dev, mounts_text)
        used = avail = 0
        ok = False
        for mp in mounts:
            try:
                st = os.statvfs(mp)
            except OSError:
                continue                  # vanished mid-run; the other mounts still count
            used += (st.f_blocks - st.f_bfree) * st.f_frsize
            avail += st.f_bavail * st.f_frsize
            ok = True
        disk = {"device": dev, "total_bytes": total_bytes, "mounts": mounts,
                "used_bytes": None, "avail_bytes": None, "pct": None}
        if ok:
            disk["used_bytes"] = used
            disk["avail_bytes"] = avail
            denom = used + avail
            if denom:
                disk["pct"] = used / denom * 100.0
        disks.append(disk)
    return disks


def scan_usb_devices(usb_dir="/sys/bus/usb/devices", tty_glob=None,
                     block_dir="/sys/block"):
    """Enumerate the USB peripherals worth watching for presence.

    Skipped: root hubs (names like "usb1"), class-9 hub devices, and unnamed
    infrastructure (no product string AND no serial - e.g. the SoC-internal
    0424:7800 device on a Raspberry Pi). The identity key always includes the
    port path because both CP210x bridges share iSerial "0001"; replugging into
    another port is reported as OFFLINE + new ONLINE, which is the wanted signal.

    Returns {key: info} - one observation snapshot of /sys right now (F19 moved
    the storage size/mount details out of here into storage_info()).
    """
    ttys = _tty_to_usb(tty_glob)
    blocks = _block_to_usb(block_dir)

    devices = {}
    try:
        names = sorted(os.listdir(usb_dir))
    except OSError:
        return devices
    for name in names:
        if not _USB_DEV_NAME_RE.match(name):
            continue                      # root hubs (usb1, usb2) etc.
        d = os.path.join(usb_dir, name)
        vid = _read_sys(os.path.join(d, "idVendor"))
        pid = _read_sys(os.path.join(d, "idProduct"))
        if not vid or not pid:
            continue                      # mid-enumeration / vanishing device
        product = _read_sys(os.path.join(d, "product"))
        serial = _read_sys(os.path.join(d, "serial"))
        dev_class = _read_sys(os.path.join(d, "bDeviceClass")).lower()
        if dev_class == "09":
            continue                      # hub: a vanished hub takes its children with it
        tts = ttys.get(name, [])
        blks = blocks.get(name, [])
        if not product and not serial and not tts and not blks:
            continue                      # unnamed infrastructure (e.g. 0424:7800)

        # F19: size + mount info moved to the dedicated Storage section; keep only the
        # bare block device name here so watchdog rows still map 1:1 onto storage rows.
        # F34: append the USB serial string so every tracked device (even a hub-less
        # stick like the NESDR receiver) is identifiable without opening the case.
        details = list(tts) + blks
        if serial:
            details.append(f"SN {serial}")

        kinds = []
        if tts:
            kinds.append("UART bridge")
        if blks:
            kinds.append("USB storage")
        key = f"{vid}:{pid}" + (f":{serial}" if serial else "") + f":{name}"
        devices[key] = {
            "label": product or f"{vid}:{pid}",
            "key": key,
            "type": "+".join(kinds) if kinds else "other",
            "port_path": name,
            "serial": serial or "-",
            "details": details,
        }
    return devices


def _parse_iso_utc(s):
    try:
        return datetime.strptime(s, "%Y-%m-%d %H:%M:%S UTC").replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None


def merge_usb_state(current, prev_devices, now_utc):
    """Presence state machine.

    Present now -> ONLINE; keeps the original "since" if already ONLINE, else
    since = now (first observation or return after OFFLINE). Previously known
    but absent this run -> OFFLINE with since = transition time; its last_seen
    stays at the moment it was last confirmed present.
    """
    out = {}
    now_iso = now_utc.strftime("%Y-%m-%d %H:%M:%S UTC")
    for key, info in current.items():
        prev = (prev_devices or {}).get(key) or {}
        since = prev.get("since") if prev.get("status") == "ONLINE" and prev.get("since") else now_iso
        out[key] = dict(info)
        out[key]["status"] = "ONLINE"
        out[key]["since"] = since
        out[key]["last_seen"] = now_iso
    for key, prev in (prev_devices or {}).items():
        if key not in current:
            d = dict(prev)
            # Only stamp the transition on the run that actually lost the
            # device; a device that stays OFFLINE keeps its original "since"
            # so the table can show the true offline duration.
            if prev.get("status") != "OFFLINE" or not prev.get("since"):
                d["since"] = now_iso
            d["status"] = "OFFLINE"
            out[key] = d                  # last_seen unchanged on purpose
    return out


def load_usb_state(path=USB_STATE_FILE):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        dev = data.get("devices", {})
        return dev if isinstance(dev, dict) else {}
    except (OSError, ValueError):
        return {}


def save_usb_state(devices, now_utc, path=USB_STATE_FILE):
    state = {"updated": now_utc.strftime("%Y-%m-%d %H:%M:%S UTC"), "devices": devices}
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=1)
        os.replace(tmp, path)              # atomic: readers never see a partial file
    except OSError as e:
        log(f"warning: could not write {path}: {e}")


def usb_watchdog(now_utc):
    """One cron-minute pass: enumerate, merge with persisted state, persist."""
    current = scan_usb_devices()
    devices = merge_usb_state(current, load_usb_state(), now_utc)
    save_usb_state(devices, now_utc)
    return devices


def render_usb_watchdog_html(devices, now_utc):
    """Presence table: Device | Type | Details | Status | Since | Last confirmed."""
    if not devices:
        return '<div class="none">no USB peripherals tracked yet</div>'

    def time_cell(iso_str):
        raw = htmllib.escape(str(iso_str or "-"))
        dt = _parse_iso_utc(str(iso_str or ""))
        if dt is None:
            return f'<td title="{raw}">{raw}</td>'
        secs = max(0, int((now_utc - dt).total_seconds()))
        return (f'<td data-sort="{int(dt.timestamp())}" title="{raw}">'
                f'{humanize_secs(secs)} ago</td>')

    trs = []
    for i, key in enumerate(sorted(devices)):
        info = devices[key]
        status = str(info.get("status", "?"))
        if status == "ONLINE":
            status_html = '<span style="color:#7f7">ONLINE</span>'
        else:
            status_html = (f'<span style="color:#f55" '
                           f'title="{htmllib.escape(str(info.get("since", "")))}">{status}</span>')
        details = htmllib.escape("; ".join(info.get("details") or []) or "-")
        trs.append(
            f'<tr data-order="{i}">'
            f'<td title="{htmllib.escape(key)}">{htmllib.escape(str(info.get("label", key)))}</td>'
            f"<td>{info.get('type', 'other')}</td>"
            f"<td>{details}</td>"
            f"<td>{status_html}</td>"
            + time_cell(info.get("since"))
            + time_cell(info.get("last_seen"))
            + "</tr>")

    return ('<table class="sortable" id="tbl-usb-wd"><thead><tr>'
            '<th>Device</th><th>Type</th><th>Details</th><th>Status</th>'
            "<th>Since (status age)</th><th>Last confirmed (UTC)</th>"
            f'</tr></thead><tbody>{"".join(trs)}</tbody></table>'
            + '\n<p style="font-size:11px;color:#575;margin:4px 0 0">'
            'identity = vendor:product[:serial]:port path &middot; replugging into another port '
            'shows up as OFFLINE + new ONLINE &middot; state persists across reboots in '
            '/var/lib/meshcore/usb-state.json &middot; display only, no commands fired yet</p>')


def render_storage_html(storages):
    """Storage table (F19): Device | Total size | Used | Available | Used % | Mounted at.

    Byte cells carry data-sort = raw bytes so the shared sort JS orders them
    numerically; a disk without any readable mount renders "-" in the usage cells."""
    if not storages:
        return '<div class="none">no physical storage detected</div>'

    def bytes_cell(value):
        if value is None:
            return "<td>-</td>"
        return f'<td class="num" data-sort="{value}">{_human_bytes(value)}</td>'

    trs = []
    for i, d in enumerate(storages):
        pct = (f'<td class="num" data-sort="{d["pct"]:.1f}">{d["pct"]:.1f} %</td>'
               if d["pct"] is not None else "<td>-</td>")
        mounts = ", ".join(htmllib.escape(m) for m in d["mounts"]) or "&mdash;"
        trs.append(
            f'<tr data-order="{i}">'
            f"<td>{d['device']}</td>"
            + bytes_cell(d["total_bytes"])
            + bytes_cell(d["used_bytes"])
            + bytes_cell(d["avail_bytes"])
            + pct
            + f"<td>{mounts}</td></tr>")

    return ('<table class="sortable" id="tbl-storage"><thead><tr>'
            "<th>Device</th>"
            '<th class="num">Total size</th><th class="num">Used</th>'
            '<th class="num">Available</th><th class="num">Used %</th>'
            f"<th>Mounted at</th></tr></thead><tbody>{''.join(trs)}</tbody></table>")


# ---------------------------------------------------------------------------
# Temperatures (F25)
#
# The Pi 3 B+ has exactly ONE physical thermal sensor: the SoC thermal zone.
# vcgencmd measure_temp (also with -m cpu/gpu/core/soc/pmu) reads that same
# sensor through the GPU mailbox - measured identical on the box - so it is a
# fallback reader, never a second table row. Should future hardware expose
# more zones (gpu-thermal, a w1 1-wire sensor...), extra rows appear on their
# own; THERMAL_TYPE_LABEL maps kernel zone types to display names.
# Absolute min/max are permanent across reboots in TEMPS_STATE_FILE (same
# pattern as nodes-ever.json / usb-state.json); reset = delete the file.

THERMAL_TYPE_LABEL = {"cpu-thermal": "SoC", "gpu-thermal": "GPU"}
VCGENCMD_TEMP_RE = re.compile(r"temp=(-?\d+(?:\.\d+)?)'C")


def read_temps(thermal_glob=THERMAL_GLOB, vcgencmd=VCGENCMD):
    """Current temperatures in degC, one entry per sensor source (F25).

    Primary source are the kernel thermal zones (millidegrees in sysfs); only
    the sane range -50..150 degC survives (an unbound sensor reads absurd
    values). When no zone could be read at all, fall back to
    vcgencmd measure_temp — same SoC sensor on this hardware, labelled
    "SoC" either way.
    """
    temps = []
    for zone in sorted(glob.glob(thermal_glob)):
        try:
            with open(os.path.join(zone, "temp"), encoding="ascii") as f:
                raw = int(f.read().strip())
            with open(os.path.join(zone, "type"), encoding="ascii") as f:
                ztype = f.read().strip()
        except (OSError, ValueError):
            continue
        c = round(raw / 1000.0, 1)
        if -50 < c < 150:
            temps.append({"source": THERMAL_TYPE_LABEL.get(ztype, ztype or zone),
                          "c": c})
    if not temps and os.access(vcgencmd, os.X_OK):
        try:
            out = subprocess.run([vcgencmd, "measure_temp"],
                                 capture_output=True, text=True, timeout=5).stdout
            m = VCGENCMD_TEMP_RE.search(out)
            c = round(float(m.group(1)), 1) if m else None
        except (OSError, subprocess.TimeoutExpired, ValueError):
            c = None
        if c is not None and -50 < c < 150:
            temps.append({"source": "SoC", "c": c})
    return temps


def load_temps_ever(path=TEMPS_STATE_FILE):
    """Absolute min/max history per source; {} when absent or corrupt (F25)."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        srcs = data.get("sources", {})
        return srcs if isinstance(srcs, dict) else {}
    except (OSError, ValueError):
        return {}


def update_temps_ever(temps, now_utc, path=TEMPS_STATE_FILE):
    """Merge this run's readings into the permanent min/max state (F25).

    Each source keeps {"min", "min_at", "max", "max_at"}; the timestamps use
    the same "... UTC" format as the other state files. Sources that vanish
    from the readings keep their history; records with junk values are
    reinitialised from the current reading (self-healing). Written atomically
    (tmp + os.replace) only when a value actually changed; the merged dict is
    returned for rendering."""
    ever = load_temps_ever(path)
    stamp = now_utc.strftime("%Y-%m-%d %H:%M UTC")
    changed = False
    for t in temps:
        rec = ever.get(t["source"])
        c = t["c"]
        if not isinstance(rec, dict) or not all(
                isinstance(rec.get(k), (int, float)) for k in ("min", "max")):
            ever[t["source"]] = {"min": c, "min_at": stamp, "max": c, "max_at": stamp}
            changed = True
            continue
        if c < rec["min"]:
            rec["min"], rec["min_at"] = c, stamp
            changed = True
        if c > rec["max"]:
            rec["max"], rec["max_at"] = c, stamp
            changed = True
        ever[t["source"]] = rec
    if changed:
        tmp = path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"updated": stamp, "sources": ever}, f, indent=1)
            os.replace(tmp, path)          # atomic: readers never see a partial file
        except OSError as e:
            log(f"warning: could not write {path}: {e}")
    return ever


def render_temps_html(temps, ever):
    """Temperatures table (F25): Source | Now | Abs min | Abs max, all in degC.

    The min/max cells show the recorded date+time (UTC) under the number;
    data-sort carries the plain value so the shared sort JS orders the
    columns numerically."""
    sources = sorted({t["source"] for t in temps} | set(ever or {}))
    if not sources:
        return '<div class="none">no temperature sensor found</div>'
    now_by_src = {t["source"]: t["c"] for t in temps}

    def temp_cell(value, when=None):
        if value is None:
            return "<td>-</td>"
        txt = f"{value:.1f} &deg;C"
        if when:
            txt += ('<br><span style="font-size:11px;color:#575">'
                    f"{htmllib.escape(str(when))}</span>")
        return f'<td class="num" data-sort="{value:.1f}">{txt}</td>'

    trs = []
    for i, src in enumerate(sources):
        rec = ever.get(src) or {}
        trs.append(
            f'<tr data-order="{i}">'
            f"<td>{htmllib.escape(src)}</td>"
            + temp_cell(now_by_src.get(src))
            + temp_cell(rec.get("min"), rec.get("min_at"))
            + temp_cell(rec.get("max"), rec.get("max_at"))
            + "</tr>")
    table = ('<table class="sortable" id="tbl-temps"><thead><tr><th>Source</th>'
             '<th class="num">Now</th><th class="num">Abs min (UTC)</th>'
             f'<th class="num">Abs max (UTC)</th></tr></thead><tbody>{"".join(trs)}</tbody></table>')
    return (table + '\n<p style="font-size:11px;color:#575;margin:4px 0 0">'
            'one physical sensor on the Pi 3 B+ (the SoC); vcgencmd cpu/gpu reads share it '
            "&middot; min/max are permanent across reboots in "
            "/var/lib/meshcore/temps-ever.json (delete that file to reset)</p>")


# ---------------------------------------------------------------------------
# Network interfaces (F26)
#
# Live overview of how to reach this box: one table row per interface (lo
# dropped - it tells nobody how to connect) with link state, MAC and every
# IPv4/IPv6 address incl. scope labels (global / ULA / link) and lease hints
# for dynamic addresses (the public IPv6 rotates every ~40 min; the page is
# the natural place to read the current one). Source is iproute2 JSON, one
# subprocess read each per run (same style as timedatectl / vcgencmd).
# No state file: this is a snapshot by design - interface *history* is the
# USB watchdog's job (F12). Static non-default routes (the Hamnet 44/8
# referrals via eth0) show as one compact footer line.

def network_info(ip_cmd=IP_CMD):
    """Live interface + route snapshot (F26); {} when iproute2 is unusable."""

    def ip_json(args):
        try:
            out = subprocess.run([ip_cmd, "-j"] + args, capture_output=True,
                                 text=True, timeout=5).stdout
            data = json.loads(out)
            return data if isinstance(data, list) else None
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return None

    addrs, routes = ip_json(["addr", "show"]), ip_json(["route", "show"])
    if addrs is None or routes is None:
        return {}

    # Default route: older iproute2 writes dst "default", newer omits/nulls
    # it; the route protocol key is "proto" (new) or "protocol" (this box).
    # Lowest metric wins.
    def is_default(r):
        return (r.get("dst") or "default") == "default"

    def rproto(r):
        return r.get("proto") or r.get("protocol") or ""

    defaults = sorted((r for r in routes if is_default(r)),
                      key=lambda r: r.get("metric") or 0)
    default = defaults[0] if defaults else {}

    # Static non-default routes grouped by gateway+dev (Hamnet 44/8 lines).
    groups = {}
    for r in routes:
        if r.get("dst") and not is_default(r) and rproto(r) == "static":
            groups.setdefault((r.get("gateway") or "-", r.get("dev") or "-"), []).append(r["dst"])
    statics = []
    for (gw, dev), dsts in sorted(groups.items()):
        tag = " (Hamnet)" if any(d.startswith("44.") for d in dsts) else ""
        statics.append(f"{', '.join(sorted(dsts))} via {gw} dev {dev}{tag}")

    ifaces = []
    for a in addrs:
        name = a.get("ifname") or "?"
        if name == "lo":
            continue
        flags = a.get("flags") or []
        if "LOWER_UP" in flags and "UP" in flags:
            state = "UP"
        elif "UP" in flags:
            state = "up, no carrier"
        else:
            state = "DOWN"
        v4, v6 = [], []
        for ai in a.get("addr_info") or []:
            lease = ai.get("valid_lft")
            if not isinstance(lease, int):
                lease = ai.get("valid_life_time")   # iproute2 >= 6.x key
            entry = {"addr": ai.get("local") or "?", "prefix": ai.get("prefixlen"),
                     "dynamic": bool(ai.get("dynamic")),
                     "lease_s": lease if isinstance(lease, int) else None}
            if ai.get("family") == "inet":
                v4.append(entry)
            elif ai.get("family") == "inet6":
                addr6 = entry["addr"]
                if addr6.startswith("fe80:"):
                    entry["scope"] = "link"
                elif addr6.startswith(("fd", "fc")):
                    entry["scope"] = "ULA"
                else:
                    entry["scope"] = "global"
                v6.append(entry)
        ifaces.append({"iface": name, "state": state,
                       "mac": a.get("mac") or a.get("address") or "-",
                       "v4": v4, "v6": v6,
                       "default": bool(default.get("dev") == name)})
    return {"ifaces": ifaces, "default": default, "statics": statics}


def render_network_html(nets):
    """Network interfaces table (F26): Interface | State | MAC | IPv4 | IPv6.

    Extra addresses of one interface stack inside their cell; scope labels
    and dynamic-lease remainders render in the small grey style. The
    interface carrying the default route is tagged in its name cell."""
    ifaces = (nets or {}).get("ifaces") or []
    if not ifaces:
        return '<div class="none">no network info (iproute2 unreadable?)</div>'

    def addr_cell(entries):
        if not entries:
            return "<td>&mdash;</td>"
        parts = []
        for e in entries:
            txt = f"{e['addr']}/{e['prefix']}"
            extras = []
            if e.get("scope"):
                extras.append(e["scope"])
            if e.get("dynamic"):
                if isinstance(e.get("lease_s"), int) and 0 < e["lease_s"] < 4294967295:
                    extras.append(f"lease {humanize_secs(e['lease_s'])}")
                else:
                    # some iproute2 JSON builds omit lifetimes entirely
                    extras.append("dynamic")
            if extras:
                txt += (' <span style="font-size:11px;color:#575">('
                        + " ".join(extras) + ")</span>")
            parts.append(txt)
        return "<td>" + "<br>".join(parts) + "</td>"

    trs = []
    for i, d in enumerate(ifaces):
        badge = (' <span style="font-size:11px;color:#575">(default route)</span>'
                 if d.get("default") else "")
        trs.append(
            f'<tr data-order="{i}">'
            f'<td data-sort="{htmllib.escape(d["iface"])}">{htmllib.escape(d["iface"])}{badge}</td>'
            f"<td>{htmllib.escape(d['state'])}</td>"
            f"<td>{htmllib.escape(d['mac'])}</td>"
            + addr_cell(d["v4"]) + addr_cell(d["v6"]) + "</tr>")
    table = ('<table class="sortable" id="tbl-net"><thead><tr><th>Interface</th>'
             "<th>State</th><th>MAC</th><th>IPv4</th>"
             f'<th>IPv6</th></tr></thead><tbody>{"".join(trs)}</tbody></table>')
    lines = []
    default = (nets or {}).get("default") or {}
    if default:
        line = (f"default route via {default.get('dev', '?')}: gateway "
                f"{default.get('gateway', '-')}")
        if default.get("prefsrc"):
            line += f", source {default['prefsrc']}"
        lines.append(line)
    lines.extend((nets or {}).get("statics") or [])
    footer = " &middot; ".join(htmllib.escape(ln) for ln in lines) if lines else "no routes reported"
    return (table + '\n<p style="font-size:11px;color:#575;margin:4px 0 0">'
            + footer + "</p>")


# ============================================================================
# Network self-heal (F36)
#
# The counter-question to the F26 snapshot: that table showed an interface without
# an IPv4 for 26 h on 2026-11-29 while nothing reacted. So this counts the minutes
# an interface stays IPv4-less and, past the threshold, walks a fixed ladder of
# repair steps (link bounce -> driver reload -> NM reconnect), one step per
# cooldown window. Everything it does lands in net-heal.json, under the network
# table and in the log's ok-line - whoever opens the page the next morning sees
# both the outage and what was tried.
# ============================================================================

def net_iface_has_v4(nets, iface):
    """F36: True when the tracked interface is present and carries an IPv4.

    A missing interface counts as down too - a driver that vanished (mid-reload,
    dead hardware) has no IPv4 either."""
    for d in (nets or {}).get("ifaces") or []:
        if d.get("iface") == iface:
            return bool(d.get("v4"))
    return False


def net_v4_addrs(nets):
    """F37: every IPv4 address in the F26 snapshot, as plain strings."""
    out = []
    for d in (nets or {}).get("ifaces") or []:
        for a in d.get("v4") or []:
            addr = a.get("addr") if isinstance(a, dict) else a
            if addr:
                out.append(str(addr))
    return out


def load_net_heal_state(path=NET_HEAL_STATE_FILE):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_net_heal_state(state, path=NET_HEAL_STATE_FILE):
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=1)
        os.replace(tmp, path)              # atomic, as in save_usb_state
    except OSError as e:
        log(f"warning: could not write {path}: {e}")


def _net_heal_tool(name):
    """Absolute path of an allowed helper (sudo runs with secure_path)."""
    for d in NET_HEAL_TOOL_DIRS:
        p = os.path.join(d, name)
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


def run_privileged(argv, timeout=25):
    """F36: run one ladder command as root. Returns its exit code, or a marker:
    -1 rejected (not allowlisted / bad argv), -2 binary not found, -3 start failed.

    Never raises - a repair step must not take the cron run down with it."""
    if not argv or not all(isinstance(a, str) for a in argv):
        return -1
    base = argv[0]
    if base == "sleep":
        try:
            secs = float(argv[1]) if len(argv) > 1 else 1.0
        except ValueError:
            return -1
        time.sleep(max(0.0, min(secs, 30.0)))
        return 0
    if base not in NET_HEAL_ALLOWED:
        log(f"warning: net-heal: refusing '{base}' (not one of "
            f"{', '.join(NET_HEAL_ALLOWED)})")
        return -1
    tool = _net_heal_tool(base)
    if tool is None:
        log(f"warning: net-heal: '{base}' not found in "
            f"{':'.join(NET_HEAL_TOOL_DIRS)}")
        return -2
    try:
        res = subprocess.run(["sudo", "-n", tool] + argv[1:], capture_output=True,
                             text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as e:
        log(f"warning: net-heal: '{' '.join(argv)}' could not run: {e}")
        return -3
    if res.returncode:
        log(f"warning: net-heal: '{' '.join(argv)}' rc={res.returncode}: "
            f"{(res.stderr or res.stdout or '').strip()[:160]}")
    return res.returncode


def net_heal_cmds(step, iface):
    """F36: argv list for one ladder step, '{iface}' filled in."""
    out = []
    for argv in (step[1] if isinstance(step, tuple) else []):
        if isinstance(argv, list) and argv and all(isinstance(a, str) for a in argv):
            out.append([a.replace("{iface}", iface) for a in argv])
    return out


def net_self_heal(nets, now_utc, cfg=None, runner=None, rebooter=None,
                  path=NET_HEAL_STATE_FILE, rescue=None):
    """One cron-minute pass of the F36 watchdog. Returns the state dict, or None
    when the feature is switched off (then nothing is read, run or written).

    Counting is per cron-minute (the engine runs once a minute). A streak of
    cfg["after_min"] minutes without IPv4 opens an episode; each episode escalates
    through NET_HEAL_LADDER, one step per cfg["cooldown_min"] minutes, at most
    cfg["max_attempts"] steps. Recovery closes the episode and resets the counters;
    attempts stay in the state file for cfg["keep_min"] minutes. `rescue` is the
    F39 rescue lock (if any); it is handed to rung 4, where reboot_execute()
    refuses the reboot."""
    cfg = cfg or NET_HEAL
    iface = cfg.get("iface") or ""
    if not iface:
        return None
    runner = runner or run_privileged
    rebooter = rebooter or reboot_execute
    if not (nets or {}).get("ifaces"):
        # iproute2 unreadable -> the snapshot says nothing about IPv4. Neither
        # count nor repair on a broken measurement (that would reload a healthy
        # driver just because `ip` failed); keep the persisted state untouched.
        return load_net_heal_state(path) or None
    st = load_net_heal_state(path)
    if st.get("iface") not in (None, iface):
        st = {}                       # tracked interface changed -> start fresh
    # counters always exist in the written file, so the page/state never guess
    for _k in ("down_runs", "episode", "episode_attempts", "episode_reboots",
               "healed"):
        if not isinstance(st.get(_k), int):
            st[_k] = 0
    now_epoch = int(now_utc.timestamp())
    now_iso = now_utc.strftime("%Y-%m-%d %H:%M:%S UTC")
    keep_s = int(cfg.get("keep_min") or 0) * 60
    attempts = [a for a in (st.get("attempts") or [])
                if isinstance(a, dict) and isinstance(a.get("at_epoch"), int)
                and now_epoch - a["at_epoch"] <= keep_s][-20:]

    if net_iface_has_v4(nets, iface):
        if int(st.get("down_runs") or 0):
            # back online: close the episode; count it as healed only if we acted
            down_for = now_epoch - int(st.get("down_since_epoch") or now_epoch)
            st["recovered_at"] = now_iso
            st["down_last_s"] = max(0, down_for)
            if int(st.get("episode_attempts") or 0):
                st["healed"] = int(st.get("healed") or 0) + 1
                log(f"net-heal: {iface} has its IPv4 back after {down_for} s "
                    f"({st['episode_attempts']} attempt(s))")
        st["down_runs"] = 0
        st["down_since"] = None
        st["down_since_epoch"] = None
        st["episode_attempts"] = 0
        st["episode_reboots"] = 0
    else:
        runs = int(st.get("down_runs") or 0) + 1
        if runs == 1:
            st["episode"] = int(st.get("episode") or 0) + 1
            st["down_since"] = now_iso
            st["down_since_epoch"] = now_epoch
            st["episode_attempts"] = 0
            st["episode_reboots"] = 0
        st["down_runs"] = runs
        done = int(st.get("episode_attempts") or 0)
        last_at = attempts[-1].get("at_epoch") if attempts else None
        ready = (runs >= int(cfg.get("after_min") or 1)
                 and done < int(cfg.get("max_attempts") or 0)
                 and done < len(NET_HEAL_LADDER)
                 and (last_at is None
                      or now_epoch - int(last_at) >= int(cfg.get("cooldown_min") or 1) * 60))
        if ready:
            step = NET_HEAL_LADDER[done]
            if str(step[0]) == "reboot":
                # F37 rung 4, guarded three ways: the box config must ask for it, an
                # episode may reboot only cfg["max_reboots_per_episode"] times, and
                # reboot_execute() itself refuses anything but a plain reboot.
                reboots = int(st.get("episode_reboots") or 0)
                if not cfg.get("reboot_as_last_resort"):
                    # F37 off: the ladder ends exactly where F36 ended it - no
                    # attempt is recorded, an existing box changes nothing
                    pass
                elif reboots >= int(cfg.get("max_reboots_per_episode") or 0):
                    st["episode_attempts"] = done + 1
                    log(f"net-heal: step 4 'reboot' skipped - this episode already "
                        f"rebooted {reboots}x")
                else:
                    st["episode_reboots"] = reboots + 1
                    dry = cfg.get("dry_run")
                    rc = rebooter(f"net-heal episode {int(st.get('episode') or 0)}: "
                                  f"{iface} still without IPv4 after 3 ladder steps",
                                  kind="net-heal",
                                  dry_run=dry if isinstance(dry, bool) else None,
                                  rescue=rescue)
                    attempts.append({"at": now_iso, "at_epoch": now_epoch,
                                     "episode": int(st.get("episode") or 0),
                                     "step": done + 1, "label": "reboot",
                                     "rcs": [rc], "ok": rc == 0})
                    st["episode_attempts"] = done + 1
                    log(f"net-heal: {iface} without IPv4 for {runs} min -> step 4 "
                        f"'reboot' requested rc={rc}")
            else:
                rcs = [runner(argv) for argv in net_heal_cmds(step, iface)]
                ok = bool(rcs) and all(rc == 0 for rc in rcs)
                attempts.append({"at": now_iso, "at_epoch": now_epoch,
                                 "episode": int(st.get("episode") or 0),
                                 "step": done + 1, "label": str(step[0]),
                                 "rcs": rcs, "ok": ok})
                st["episode_attempts"] = done + 1
                log(f"net-heal: {iface} without IPv4 for {runs} min -> step {done + 1} "
                    f"'{step[0]}' rcs={rcs}")
    st["attempts"] = attempts
    st["iface"] = iface
    st["updated"] = now_iso
    save_net_heal_state(st, path)
    return st


def _net_heal_recent(st, now_utc, cfg=None):
    """F36: attempts still worth showing (inside the keep window)."""
    cfg = cfg or NET_HEAL
    cutoff = int(now_utc.timestamp()) - int(cfg.get("keep_min") or 0) * 60
    return [a for a in (st or {}).get("attempts") or []
            if isinstance(a, dict) and isinstance(a.get("at_epoch"), int)
            and a["at_epoch"] >= cutoff]


def net_heal_tag(st, now_utc, cfg=None):
    """F36: short ok-line tag, or None when there is nothing to report."""
    if not st:
        return None
    iface = st.get("iface") or "?"
    runs = int(st.get("down_runs") or 0)
    recent = _net_heal_recent(st, now_utc, cfg)
    if not runs and not recent:
        return None
    last = recent[-1] if recent else None
    act = ""
    if last:
        act = (" " if last.get("ok") else " FAILED ") + str(last.get("label", "?"))
        if not last.get("ok"):
            act += " rc=" + "/".join(str(r) for r in last.get("rcs") or [])
    if runs:
        return f"net-heal {iface} down {runs} min{act}"
    return f"net-heal {iface} recovered {int(st.get('down_last_s') or 0)} s{act}"


# F49: WLAN snapshot of the radio chips plus an on-demand SSID scan of the box.
# Two sources, deliberately apart: the CHIP answers over the serial console
# (--wifistat, every minute inside the flock window), the SSID LIST can only come
# from the Pi (4.40a has no console scan) — and only on a button press, never on
# a minute timer on a connected interface. The marker pattern is F24's; scanning
# itself never enables or reconfigures any radio (F36's assumptions stay intact).
WLAN_SCAN_TIMEOUT_S = 15


def find_wifi_iface(sys_net="/sys/class/net"):
    """The box's WLAN interface in operstate "up", or None. Detected via
    /sys/.../phy80211 — the old /sys/.../wireless symlink does not exist for
    fullMAC/cfg80211 devices on either Pi family (measured 2026-12-08)."""
    try:
        names = sorted(os.listdir(sys_net))
    except OSError:
        return None
    for n in names:
        if not os.path.isdir(os.path.join(sys_net, n, "phy80211")):
            continue
        try:
            with open(os.path.join(sys_net, n, "operstate"), encoding="utf-8") as f:
                if f.read().strip() == "up":
                    return n
        except OSError:
            continue
    return None


def consume_wlan_scan_request(path=WLAN_SCAN_REQUEST):
    """True when a scan request was pending. The marker is ALWAYS removed here —
    same one-shot discipline as the F24 settime marker (junk is not retried)."""
    try:
        os.remove(path)
        return True
    except FileNotFoundError:
        return False
    except OSError as e:
        log(f"warning: could not remove {path}: {e}")
        return False


def run_wlan_scan(iface, state_path=WLAN_SCAN_STATE, nmcli="nmcli",
                  timeout_s=WLAN_SCAN_TIMEOUT_S, now_utc=None):
    """One SSID snapshot via `nmcli dev wifi list --rescan yes`. SIGNAL here is
    NM's 0..100 quality, NOT dBm (measured) — shown as %. Several BSSes of one
    SSID collapse to the strongest: at a site one asks which networks EXIST.
    Written atomically (pattern F22); the result's age is its own truth."""
    now_utc = now_utc or datetime.now(timezone.utc)
    best = {}
    err = None
    try:
        p = subprocess.run([nmcli, "-t", "-f", "SIGNAL,CHAN,SSID", "dev", "wifi",
                            "list", "--rescan", "yes"],
                           capture_output=True, text=True, timeout=timeout_s)
        if p.returncode != 0:
            err = ((p.stderr or "").strip() or f"nmcli rc={p.returncode}")[:200]
        for ln in (p.stdout or "").splitlines():
            parts = ln.strip().split(":", 2)
            if len(parts) != 3 or not parts[2]:
                continue
            sig, chan, ssid = parts
            try:
                sig = int(sig)
            except ValueError:
                sig = None
            cur = best.get(ssid)
            if cur is None or (sig is not None and (cur.get("signal") is None
                                                    or sig > cur["signal"])):
                best[ssid] = {"ssid": ssid, "signal": sig, "chan": chan or None}
    except (OSError, subprocess.SubprocessError) as e:
        err = str(e)[:200]
    payload = {"schema": 1,
               "scanned_utc": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
               "iface": iface,
               "ssids": sorted(best.values(), key=lambda s: s["ssid"]),
               "error": err}
    try:
        os.makedirs(os.path.dirname(state_path), exist_ok=True)
        tmp = state_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, state_path)
    except OSError as e:
        log(f"warning: wlan-scan state write failed: {e}")
    return payload


def load_wlan_scan(path=WLAN_SCAN_STATE):
    """F49: the last scan snapshot; {} when there is none yet (loader discipline
    as everywhere: missing/corrupt = the section explains itself, no crash)."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def wlan_dev_tag(infos):
    """F49: cron-ok tag when the set of radio-chip WLAN states CHANGES — flaps
    land in the log without shouting every minute (sentinel file pattern .keymap-last)."""
    bits = []
    for info in infos:
        if info.get("role") != "meshcom":
            continue
        w = info.get("wlan") or {}
        st = w.get("stat") or "unknown"
        rss = w.get("rssi")
        bits.append(os.path.basename(info.get("port") or "?") + "=" + st
                    + (f"({rss} dB)" if st == "up" and rss is not None else ""))
    if not bits:
        return None
    now_txt = " ".join(bits)
    prev = None
    try:
        with open(WLAN_DEV_SENTINEL, encoding="utf-8") as f:
            prev = f.read().strip()
    except OSError:
        pass
    if prev == now_txt:
        return None
    try:
        tmp = WLAN_DEV_SENTINEL + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(now_txt)
        os.replace(tmp, WLAN_DEV_SENTINEL)
    except OSError:
        pass
    return "wlan-dev " + (f"{prev} -> " if prev else "") + now_txt


WLAN_SCAN_JS = """
<script>
(function () {
    var btn = document.getElementById('wlan-scan-btn');
    if (!btn) return;
    btn.onclick = function () {
        var msg = document.getElementById('wlan-scan-msg');
        msg.textContent = 'queueing scan \\u2026';
        btn.disabled = true;
        // body:'' matters: lighttpd answers body-less POSTs with 411 (measured
        // on raspi-sdr 2026-12-08), nginx is lenient — send an explicit empty
        // body so the button works on every proxy.
        fetch('/wlan-scan', {method: 'POST', body: ''})
          .then(function (r) {
              return r.json().then(function (d) { return [r.status, d]; },
                                    function () { return [0, {}]; });
          })
          .then(function (rd) {
              var d = rd[1];
              if (d.queued) msg.textContent = 'scan queued \\u2014 result within \\u22481 min';
              else if (d.skipped) msg.textContent = 'cooldown: ' + (d.reason || '?');
              else msg.textContent = 'error: ' + (d.error || 'unknown (HTTP ' + rd[0] + ')');
              btn.disabled = false;
          })
          .catch(function (e) { msg.textContent = 'error: ' + e; btn.disabled = false; });
    };
})();
</script>"""


def render_wlan_scan_html(scan, now_utc, iface):
    """F49: the SSID sub-block under "Network interfaces". Honest in all three
    states: no working WLAN interface here (raspi-sdr), no scan yet, or the list
    with the age of its facts. The button only queues a marker — the engine
    scans in its next run, so this is also what "result in ~1 min" means."""
    if iface is None:
        return ('<div style="margin-top:4px"><div class="none">kein WLAN-Interface '
                'in Betrieb an dieser Box</div></div>')
    head = ""
    body = ""
    if not scan:
        head = "no WLAN scan yet"
    elif scan.get("error"):
        head = ('<b style="color:#c33">last scan failed:</b> '
                + htmllib.escape(str(scan["error"])))
        scanned = apt_probed_age(scan.get("scanned_utc"), now_utc)
        if scanned:
            head += " (" + htmllib.escape(scanned) + ")"
    else:
        ssids = [s for s in (scan.get("ssids") or []) if isinstance(s, dict)]
        scanned = apt_probed_age(scan.get("scanned_utc"), now_utc)
        head = (f"WLAN scan ({htmllib.escape(str(scan.get('iface') or iface))}): "
                f"{len(ssids)} SSID(s), last scan "
                + htmllib.escape(str(scan.get("scanned_utc") or "?"))
                + (f" ({htmllib.escape(scanned)})" if scanned else ""))
        if ssids:
            trs = []
            for i, s in enumerate(ssids):
                sig = s.get("signal")
                trs.append(
                    f'<tr data-order="{i}">'
                    f'<td data-sort="{htmllib.escape(str(s.get("ssid")))}">'
                    f'{htmllib.escape(str(s.get("ssid")))}</td>'
                    + (f"<td>{int(sig)} %</td>" if isinstance(sig, int) else "<td>&mdash;</td>")
                    + (f"<td>{htmllib.escape(str(s['chan']))}</td>" if s.get("chan")
                       else "<td>&mdash;</td>") + "</tr>")
            body = ('<table class="sortable" id="tbl-wlanscan" style="margin-top:3px">'
                    "<thead><tr><th>SSID</th><th>Signal</th><th>Kanal</th></tr></thead>"
                    f"<tbody>{''.join(trs)}</tbody></table>")
    # F50: the trigger is a write action (it queues a scan on the host), so button
    # and its JS are admin-area only; the last result list stays public (F51 will
    # decide how much of that list the public page shows).
    btn = admin_only('<div style="margin-top:4px"><button id="wlan-scan-btn" class="tbtn">'
                     'Scan WLANs</button> <span id="wlan-scan-msg" '
                     'style="color:#888;font-size:11px"></span></div>' + WLAN_SCAN_JS)
    return (f'<div style="margin-top:6px;font-size:11px;line-height:1.5">{head}'
            + body + btn + "</div>")


def render_radio_devices_html(infos):
    """F49: all radio chips on one row each — Station · USB · Rolle · WLAN ·
    SSID · IPv4 · RSSI. MeshCom units answer from --wifistat (their own console,
    not iproute2); MeshCore repeaters have no WLAN at all (firmware boundary —
    the row is visibility, not a data hole; chip ids stay in "USB serial
    devices", F34). Down renders red; SSID/IP/RSSI are only ever what the chip
    actually reported (nothing is invented for a down state)."""
    rows = []
    for info in infos:
        role = info.get("role")
        if role not in ("meshcore", "meshcom"):
            continue
        port = str(info.get("port") or "?")
        station = NODE_NAME if role == "meshcore" else MESHCOM_NAME
        w = info.get("wlan") or {}
        if role == "meshcore":
            wcell = '<span style="color:#575">&mdash; kein WLAN (Repeater-FW)</span>'
            ssid = ipv4 = rssi = "&mdash;"
        elif w.get("stat") == "up":
            wcell = '<span style="color:#7f7">up</span>'
            ssid = htmllib.escape(str(w["ssid"])) if w.get("ssid") else "&mdash;"
            ipv4 = htmllib.escape(str(w["localip"])) if w.get("localip") else "&mdash;"
            rssi = (f"{int(w['rssi'])} dB" if isinstance(w.get("rssi"), int)
                    else "&mdash;")
        elif w.get("stat"):
            extra = ""
            ud, ld = w.get("uptime_s"), w.get("last_disc_ms")
            if isinstance(ud, int) and isinstance(ld, int) and ld > 0 and ud >= ld // 1000:
                extra = (f" <span style=\"font-size:11px\">(last disconnect "
                         f"{humanize_secs(ud - ld // 1000)} ago)</span>")
            wcell = (f'<b style="color:#c33">{htmllib.escape(str(w["stat"]))}</b>'
                     + extra)
            ssid = ipv4 = rssi = "&mdash;"
        else:
            wcell = '<span style="color:#575">unknown</span>'
            ssid = ipv4 = rssi = "&mdash;"
        rows.append((str(station), port, role, wcell, ssid, ipv4, rssi))
    if not rows:
        return '<div class="none">no radio device responded this run</div>'
    rows.sort(key=lambda r: (r[0], r[1]))
    trs = []
    for i, (station, port, role, wcell, ssid, ipv4, rssi) in enumerate(rows):
        trs.append(
            f'<tr data-order="{i}">'
            f'<td data-sort="{htmllib.escape(station)}">{htmllib.escape(station)}</td>'
            f'<td>{htmllib.escape(port)}</td>'
            f'<td>{ROLE_LABEL.get(role, "?")}</td>'
            f"<td>{wcell}</td><td>{ssid}</td><td>{ipv4}</td><td>{rssi}</td></tr>")
    return ('<table class="sortable" id="tbl-radio"><thead><tr><th>Station</th>'
            "<th>USB</th><th>Rolle</th><th>WLAN</th><th>SSID</th><th>IPv4</th>"
            f"<th>RSSI</th></tr></thead><tbody>{''.join(trs)}</tbody></table>")


def render_net_heal_html(st, now_utc, cfg=None):
    """F36: note under the network table - the outage in red while it lasts, then
    what was attempted. Empty when healthy and nothing happened, so a normal box
    shows no clutter."""
    if not st:
        return ""
    iface = st.get("iface") or "?"
    runs = int(st.get("down_runs") or 0)
    recent = _net_heal_recent(st, now_utc, cfg)
    if not runs and not recent:
        return ""
    bits = []
    if runs:
        dur = ""
        if isinstance(st.get("down_since_epoch"), int):
            dur = f" ({humanize_secs(int(now_utc.timestamp()) - st['down_since_epoch'])})"
        bits.append('<b style="color:#c33">' + htmllib.escape(iface) + ": no IPv4 since "
                    + htmllib.escape(str(st.get("down_since") or "?"))
                    + htmllib.escape(dur) + "</b>")
    elif st.get("recovered_at"):
        bits.append(htmllib.escape(iface) + ": IPv4 loss for "
                    + htmllib.escape(humanize_secs(int(st.get("down_last_s") or 0)))
                    + ", recovered " + htmllib.escape(str(st["recovered_at"])))
    for a in recent[-3:]:
        state = "ok" if a.get("ok") else "rc " + "/".join(str(r) for r in a.get("rcs") or [])
        bits.append("self-heal #" + str(a.get("step", "?")) + " "
                    + htmllib.escape(str(a.get("label", "?")))
                    + " @ " + htmllib.escape(str(a.get("at", "?"))) + " &rarr; "
                    + htmllib.escape(state))
    color = "#c33" if runs else "#575"
    return ('\n<p style="font-size:11px;color:' + color + ';margin:4px 0 0">'
            + " &middot; ".join(bits) + "</p>")


# --------------------------------------------------------------------------- F37
# F37: the reboot machinery. Everything in this block is the only way the engine can
# change the power state of a box, and the one rule is: reboot, never shutdown. A
# reboot costs ~60 s of dashboard/CLI time; a shutdown costs the box (Pi 3B+ has no
# WoL and the PiUSV+ firmware "v0.1.6 klu" has no wake register - verified
# 2026-12-02 by reading register 0x01: only 0x00/0x01/0x02/0x10 exist, and 0x10 is
# the shutdown timer). So reboot_execute() is the single command path, that command
# is fixed in this file, and test-f37.py fails the build if a shutdown command ever
# appears anywhere in the repo.

KERNEL_MODULES_DIR = "/lib/modules"
BOOT_ID_FILE = "/proc/sys/kernel/random/boot_id"
REBOOT_WEEK_S = 7 * 24 * 3600
# F37: a marker pairs with the following boot only inside this window. A real reboot
# is through in well under a minute here, so an older marker means the reboot never
# happened (refused, or the box was powered off) and must not excuse a later boot.
REBOOT_MARKER_MAX_AGE_S = 3600

# --------------------------------------------------------------------------- F39
# F39: boot guard. The 2026-12-02 storm reset this box about thirteen times in
# thirteen minutes, and nothing in the software noticed: the engine logged one
# pass per boot, and with F37 switched off a boot was not even classified. So the
# box now keeps its own boot history — every pass, whether or not the reboot
# policy is armed — and refuses to reboot itself again while a boot storm is
# running. Boot durations come from /proc/uptime, never from wall-clock maths:
# this box has no RTC, and in the first minutes of a boot its clock is wrong.
BOOT_GUARD_DEFAULTS = {
    "enable": True,
    "min_boots": 3,            # this many boots inside the window = storm
    "window_min": 20,          # rolling window, judged from boot durations
    "gap_margin_s": 60,        # detection lag on top of a boot's lifetime
    "keep_boots": 60,          # entries kept in boot-history.json
    # Auto-clear the lock after this long without another boot. A relocation
    # power-cycles the box on site, and nobody there can delete a file.
    "auto_clear_min": 120,
}
_BOX_BOOT_GUARD = (_BOX.get("boot_guard") if isinstance(_BOX.get("boot_guard"), dict)
                   else {})
BOOT_GUARD = dict(BOOT_GUARD_DEFAULTS)
_bv = _BOX_BOOT_GUARD.get("enable")
BOOT_GUARD["enable"] = _bv if isinstance(_bv, bool) else BOOT_GUARD_DEFAULTS["enable"]
for _bk, _bmin in (("min_boots", 2), ("window_min", 2), ("gap_margin_s", 5),
                   ("keep_boots", 5), ("auto_clear_min", 0)):
    _bv = _BOX_BOOT_GUARD.get(_bk)
    BOOT_GUARD[_bk] = (int(_bv) if isinstance(_bv, int) and not isinstance(_bv, bool)
                       and _bv >= _bmin else BOOT_GUARD_DEFAULTS[_bk])
# Boot history of the box itself, separate from reboot.json on purpose: it exists
# even when F37 is off — that is exactly the case that was blind on 2026-12-02.
BOOT_HISTORY_FILE = os.path.join(STATE_DIR, "boot-history.json")
RESCUE_LOCK_FILE = os.path.join(STATE_DIR, "rescue.lock")


def kernel_version_key(version):
    """Sort key for a kernel release string ("6.18.60+rpt-rpi-v8").

    The leading numbers compare numerically, the flavour suffix lexically - enough to
    pick the newest installed image on this box. Junk sorts first."""
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)(.*)$", str(version))
    if not m:
        return (-1, -1, -1, str(version))
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4))


def installed_kernels(modules_dir=KERNEL_MODULES_DIR):
    """Kernel releases with installed modules, oldest first ([] when unreadable).

    /lib/modules/<release> is created by the linux-image-* postinst, so this follows
    what dpkg installed without calling a helper. Superseded kernels stay listed
    until they are purged - only the newest entry decides."""
    try:
        entries = os.listdir(modules_dir)
    except OSError:
        return []
    return sorted((e for e in entries if os.path.isdir(os.path.join(modules_dir, e))),
                  key=kernel_version_key)


def running_kernel_release(release=None):
    """Release of the kernel this process was started under."""
    if isinstance(release, str) and release.strip():
        return release.strip()
    try:
        return os.uname().release
    except (AttributeError, OSError):
        return ""


def root_free_mb(mount="/"):
    """Free space on the root filesystem in MiB (None when unreadable)."""
    try:
        st = os.statvfs(mount)
    except OSError:
        return None
    return st.f_bavail * st.f_frsize // (1024 * 1024)


def boot_id(path=BOOT_ID_FILE):
    """Identity of the current boot ("" when unreadable). Changes with every boot and
    survives clock corrections - the reliable "did we just reboot" signal."""
    return read_sysfile(path)


def load_reboot_state(path=REBOOT_STATE_FILE):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_reboot_state(state, path=REBOOT_STATE_FILE):
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=1)
        os.replace(tmp, path)              # atomic, as in save_net_heal_state
    except OSError as e:
        log(f"warning: could not write {path}: {e}")


def load_reboot_marker(path=REBOOT_MARKER_FILE):
    """The "we meant to reboot" note from just before a reboot ({} when absent)."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_reboot_marker(payload, path=REBOOT_MARKER_FILE):
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=1)
        os.replace(tmp, path)
    except OSError as e:
        log(f"warning: could not write {path}: {e}")


def drop_reboot_marker(path=REBOOT_MARKER_FILE):
    try:
        os.remove(path)
    except OSError:
        pass


def window_label(cfg=None):
    """Human label of the configured window, e.g. "Sun 03:15 UTC"."""
    cfg = cfg or REBOOT
    dow = int(cfg.get("window_dow") or 0) % 7
    hh, mm = cfg.get("window_hm") or (3, 15)
    return f"{_WINDOW_DAY_NAMES[dow]} {hh:02d}:{mm:02d} UTC"


def next_window_start(now_utc, cfg=None):
    """First window start at or after now_utc (aware UTC datetime)."""
    cfg = cfg or REBOOT
    hh, mm = cfg.get("window_hm") or (3, 15)
    dow = int(cfg.get("window_dow") or 0) % 7
    start = now_utc.replace(hour=hh, minute=mm, second=0, microsecond=0)
    ahead = (dow - now_utc.weekday()) % 7
    if ahead:
        start += timedelta(days=ahead)
    if start < now_utc:                 # right weekday, but already past 03:15
        start += timedelta(days=7)
    return start


def last_window_start(now_utc, cfg=None):
    """Most recent window start at or before now_utc (aware UTC datetime)."""
    cfg = cfg or REBOOT
    hh, mm = cfg.get("window_hm") or (3, 15)
    dow = int(cfg.get("window_dow") or 0) % 7
    start = now_utc.replace(hour=hh, minute=mm, second=0, microsecond=0)
    start -= timedelta(days=(now_utc.weekday() - dow) % 7)
    if start > now_utc:                 # this week's slot has not come yet
        start -= timedelta(days=7)
    return start


def reboot_window_open(now_utc, cfg=None):
    """True while now_utc is inside the window (its start plus the tolerance band).

    A missed window is not made up on the next opportunity: the box waits for the
    next week's slot, so a box that comes back at noon never reboots at noon."""
    cfg = cfg or REBOOT
    tol = timedelta(minutes=int(cfg.get("window_tolerance_min") or 0))
    start = last_window_start(now_utc, cfg)
    return start <= now_utc <= start + tol


def reboot_blockers(nets, ups, temps, now_utc, cfg=None, net_heal=None, free_mb=None):
    """Reasons (list of strings) that speak against rebooting right now; [] = go.

    Every check is deliberately one-sided: an unreadable value blocks the reboot, it
    never authorises one. A box that cannot come back is unrecoverable from here, so
    a missing measurement means "wait"."""
    cfg = cfg or REBOOT
    out = []
    # the tracked interface must carry IPv4: a planned reboot must not gamble with a
    # link that is already broken (that case belongs to the self-heal ladder)
    iface = NET_HEAL.get("iface") or ""
    if iface and not net_iface_has_v4(nets, iface):
        out.append(f"{iface} without IPv4")
    if net_heal and int(net_heal.get("down_runs") or 0):
        out.append(f"net-heal episode running ({int(net_heal['down_runs'])} min)")
    # A planned outage is only planned if the box is found again afterwards. The
    # drill on DK0MAV (2026-12-02) showed the opposite: after the reboots DHCP
    # handed out another address (.195 -> .24) and both access paths were lost.
    # So a live reboot needs the reserved address configured AND in use right now.
    want = str(cfg.get("reserved_v4") or "")
    if not want:
        out.append("no reserved address configured (box-config: reboot.reserved_v4)")
    elif want not in net_v4_addrs(nets):
        out.append(f"this box does not use the reserved address {want}")
    if ups is None:
        out.append("piups log unreadable")
    else:
        stale = ups.get("stale_s")
        if not isinstance(stale, int) or stale > int(cfg.get("max_stale_s") or 0):
            out.append(f"piups log {stale} s old")
        ubat = (ups.get("volts") or {}).get("U_Bat")
        floor = int(cfg.get("bat_min_mv") or 0)
        if not isinstance(ubat, (int, float)):
            out.append("U_Bat unreadable")
        elif ubat < floor:
            out.append(f"U_Bat {int(ubat)} mV < {floor} mV")
    if not temps:
        out.append("no temperature reading")
    else:
        hottest = max((t.get("c") for t in temps
                       if isinstance(t.get("c"), (int, float))), default=None)
        soc_max = int(cfg.get("soc_max_c") or 0)
        if hottest is None:
            out.append("no temperature reading")
        elif hottest > soc_max:
            out.append(f"SoC {hottest} C > {soc_max} C")
    avail = free_mb if free_mb is not None else root_free_mb()
    floor = int(cfg.get("min_free_mb") or 0)
    if avail is None:
        out.append("free space unreadable")
    elif avail < floor:
        out.append(f"only {avail} MB free on /")
    return out


def reboot_budget_blockers(st, now_utc, cfg=None):
    """Budget reasons against another reboot ([] = within budget).

    Counts every reboot in the state - planned, self-heal, or one the engine only
    observed - because each of them already took the box down."""
    cfg = cfg or REBOOT
    out = []
    now_epoch = int(now_utc.timestamp())
    entries = [e for e in (st or {}).get("reboots") or []
               if isinstance(e, dict) and isinstance(e.get("at_epoch"), int)]
    last = max((e["at_epoch"] for e in entries), default=None)
    min_s = int(cfg.get("min_interval_h") or 0) * 3600
    if last is not None and now_epoch - last < min_s:
        out.append(f"last reboot {humanize_secs(now_epoch - last)} ago, "
                   f"{(last + min_s - now_epoch) // 60} min to go")
    week = [e for e in entries if now_epoch - e["at_epoch"] <= REBOOT_WEEK_S]
    cap = int(cfg.get("max_per_week") or 0)
    if len(week) >= cap:
        out.append(f"{len(week)}/{cap} reboots in the last 7 d")
    return out


def reboot_cmd_safe(cmd=REBOOT_CMD):
    """F37: the "never a shutdown" validator - True only for a plain reboot.

    Checks the shape, not just the first word: `systemctl poweroff` and
    `shutdown -r now` both contain a sanctioned word and must still be refused."""
    if not isinstance(cmd, (tuple, list)) or not cmd:
        return False
    if not all(isinstance(a, str) and a for a in cmd):
        return False
    joined = " ".join(cmd).lower()
    for bad in REBOOT_FORBIDDEN_CMDS:
        if re.search(r"(^|[\s;|&/])" + bad + r"($|[\s;|&])", joined):
            return False
    base = cmd[0].rsplit("/", 1)[-1]
    if base == "systemctl":
        return len(cmd) > 1 and cmd[1].rsplit("/", 1)[-1] == "reboot"
    return base == "reboot"


def reboot_execute(reason, dry_run=None, kind="policy", cfg=None,
                   path=REBOOT_STATE_FILE, marker_path=REBOOT_MARKER_FILE,
                   cmd=REBOOT_CMD, rescue=None):
    """F37: the only code path that changes the power state of a box. Returns the
    command's exit code, or a marker: -1 refused (unsafe command / disabled), -2
    binary not found, -3 start failed, -4 budget, -5 no reserved address, -6 the
    F39 rescue lock is in place. 0 also means "dry-run, nothing was done".

    The command is fixed in this file (REBOOT_CMD); box-config.json tunes the
    thresholds and the window and can never supply a command."""
    cfg = cfg or REBOOT
    if not reboot_cmd_safe(cmd):
        log("warning: reboot: refused "
            f"'{' '.join(str(a) for a in cmd or ())}' - only a plain reboot is "
            "allowed (a shutdown would take the box down for good)")
        return -1
    if dry_run is None:
        dry_run = bool(cfg.get("dry_run"))
    if dry_run:
        log(f"reboot: DRY-RUN - would reboot now ({kind}): {reason}")
        return 0
    if not cfg.get("enable"):
        log(f"reboot: refused - feature disabled (reason: {reason})")
        return -1
    # F39: a box that has been coming back in a row does not need another reboot,
    # it needs a human. This gate covers the F36 ladder too, which ends here.
    if rescue:
        log(f"reboot: refused - {'; '.join(boot_guard_blockers(rescue, BOOT_GUARD))} "
            f"(reason: {reason})")
        return -6
    # Both paths end here, so the address requirement is checked once, for both:
    # without a known address the box is gone after the reboot, and on this box
    # "gone" means somebody has to travel (see FEATURES.md F37).
    if not cfg.get("reserved_v4"):
        log(f"reboot: refused - no reserved address configured "
            f"(box-config: reboot.reserved_v4, reason: {reason})")
        return -5
    st = load_reboot_state(path)
    now_utc = datetime.now(timezone.utc)
    blockers = reboot_budget_blockers(st, now_utc, cfg)
    if blockers:
        log(f"reboot: skipped ({reason}): " + "; ".join(blockers))
        return -4
    now_epoch = int(now_utc.timestamp())
    now_iso = now_utc.strftime("%Y-%m-%d %H:%M:%S UTC")
    # The marker has to survive the reboot: it is what proves to the next boot that
    # this one was ours. Written and flushed before the command, never after.
    save_reboot_marker({"at": now_iso, "at_epoch": now_epoch, "kind": kind,
                        "reason": str(reason), "cmd": list(cmd),
                        "old_boot_id": boot_id()}, path=marker_path)
    tool = _net_heal_tool(cmd[0].rsplit("/", 1)[-1])
    if tool is None:
        log(f"warning: reboot: '{cmd[0]}' not found in "
            f"{':'.join(NET_HEAL_TOOL_DIRS)}")
        return -2
    # The budget entry has to be on disk BEFORE the command: `systemctl reboot`
    # blocks until the transaction is through and this process is stopped on the
    # way, so anything saved afterwards would never be saved. Without it the next
    # boot sees an empty budget and reboots again - a pending kernel that the boot
    # side does not pick up would then loop until the window closes.
    entries = [e for e in (st.get("reboots") or []) if isinstance(e, dict)]
    entries.append({"at": now_iso, "at_epoch": now_epoch, "kind": kind,
                    "reason": str(reason), "rc": None})
    st["reboots"] = entries[-20:]
    st["requested_at"] = now_iso
    save_reboot_state(st, path)
    log(f"reboot: now ({kind}): {reason}")
    try:
        os.sync()
    except AttributeError:              # not on every platform
        pass
    try:
        res = subprocess.run(["sudo", "-n", tool] + list(cmd[1:]),
                             capture_output=True, text=True, timeout=25)
    except (OSError, subprocess.SubprocessError) as e:
        log(f"warning: reboot: could not run: {e}")
        return -3
    rc = res.returncode
    if rc:
        log(f"warning: reboot: rc={rc}: "
            f"{(res.stderr or res.stdout or '').strip()[:160]}")
        st["reboots"][-1]["rc"] = rc
        try:
            save_reboot_state(st, path)
        except OSError:
            pass                # the box is going down; the entry above is what counts
    return rc


def load_boot_history(path=BOOT_HISTORY_FILE):
    """F39: {"boots": [...], "storm_at": epoch|None} — tolerant like every other
    state reader here: a missing or damaged file means "start over", never a crash
    in the cron job. `storm_at` is the newest boot the guard has already judged a
    storm: it makes an operator's `rm rescue.lock` effective — the same evidence
    must not lock the box out again until there is a new boot to look at."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {"boots": [], "storm_at": None}
    boots = data.get("boots") if isinstance(data, dict) else None
    if not isinstance(boots, list):
        boots = []
    storm_at = data.get("storm_at") if isinstance(data, dict) else None
    return {"boots": [e for e in boots if isinstance(e, dict)
                      and isinstance(e.get("boot_id"), str)
                      and isinstance(e.get("started_epoch"), int)],
            "storm_at": storm_at if isinstance(storm_at, int) else None}


def save_boot_history(data, path=BOOT_HISTORY_FILE):
    """F39: written atomically AND flushed — the point of this file is to survive
    a box that is about to be reset hard."""
    ensure_state_dir()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, sort_keys=True)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    try:
        dfd = os.open(os.path.dirname(path) or ".", os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except OSError:
        pass


def load_rescue_lock(path=RESCUE_LOCK_FILE):
    """F39: the rescue lock, or None. It is a plain file: `rm` on it is the
    operator's way back out, which is why the page has to say the path."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {}


def save_rescue_lock(payload, path=RESCUE_LOCK_FILE):
    ensure_state_dir()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=1, sort_keys=True)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def boot_storm(boots, cfg=None):
    """F39: (tripped, count, span_s) for the newest boots.

    The span is built from boot *durations*, not from clock arithmetic: boot i
    started roughly `lifetime_s + gap_margin_s` after boot i-1 started, because a
    boot is noticed at the first cron minute after it came up. Ages and wall
    clocks are ignored on purpose — with no RTC they are wrong in exactly the
    situation this has to catch.
    """
    cfg = cfg or BOOT_GUARD
    need = int(cfg.get("min_boots") or 0)
    win_s = int(cfg.get("window_min") or 0) * 60
    margin = int(cfg.get("gap_margin_s") or 0)
    newest_first = list(reversed(boots))
    span = 0
    for i in range(min(need, len(newest_first)) - 1):
        life = newest_first[i + 1].get("lifetime_s")
        if not isinstance(life, (int, float)):
            life = margin                     # killed mid pass: assume a quick loss
        span += max(0, int(life)) + margin
    n = min(len(newest_first), need)
    return (n >= need and span <= win_s), n, span


def boot_guard(now_utc, cfg=None, history_path=BOOT_HISTORY_FILE,
               rescue_path=RESCUE_LOCK_FILE, boot_id_file=BOOT_ID_FILE,
               uptime_file="/proc/uptime", stat_file="/proc/stat"):
    """F39: one pass of the boot guard; runs every cron minute, armed or not.

    Records the current boot once, measures how long the previous boot lived,
    and when several short boots follow each other it puts the box into rescue:
    a lock file that makes every automatic reboot impossible until a human (or
    the auto-clear after `auto_clear_min` without a further boot) ends it.
    """
    cfg = cfg or BOOT_GUARD
    if not cfg.get("enable"):
        return None                      # switched off: read nothing, write nothing
    now_epoch = int(now_utc.timestamp())
    now_iso = now_utc.strftime("%Y-%m-%d %H:%M:%S UTC")
    hist = load_boot_history(history_path)
    boots = hist["boots"]
    bid = boot_id(boot_id_file)
    started = boot_time_utc(now_utc, uptime_file, stat_file)
    uptime = uptime_seconds(uptime_file)
    started_epoch = int(started.timestamp()) if started else now_epoch
    clock_slewed = bool(started and abs(started_epoch - now_epoch) > CLOCK_SKEW_WARN_S)

    cur = next((e for e in reversed(boots) if e.get("boot_id") == bid), None) if bid else None
    if cur is None:
        prev = boots[-1] if boots else None
        if prev is not None:
            # Backfill only a lifetime that was never measured. A healthy long boot
            # that ends in a clean reboot already carries an honest per-minute
            # reading; overwriting it with this boot's fresh uptime (the DK0MAV
            # proof reboot 2026-12-03 turned 22 h into 49 s) would invent a short
            # boot, and two honest ones plus that phantom already read as a storm.
            # An upper bound is only useful when nothing better is known.
            if prev.get("lifetime_s") is None and isinstance(uptime, (int, float)):
                prev["lifetime_s"] = int(uptime)
                prev["lifetime_epoch"] = now_epoch
        boots.append({"boot_id": bid or "?", "started_epoch": started_epoch,
                      "started": started.strftime("%Y-%m-%d %H:%M:%S UTC") if started else now_iso,
                      "seen_epoch": now_epoch, "lifetime_s": None,
                      "clock_slewed": clock_slewed})
        log(f"boot: new boot {bid or '?'} recorded (boot #{len(boots)}, "
            f"started {boots[-1]['started']}{', clock not synced yet' if clock_slewed else ''})")
    else:
        cur["seen_epoch"] = now_epoch
        cur["clock_slewed"] = cur.get("clock_slewed") or clock_slewed
        # The lifetime of the boot we are in is kept current on every pass: if this
        # box is cut off mid pass the next one inherits the last honest reading.
        if isinstance(uptime, (int, float)):
            cur["lifetime_s"] = int(uptime)
    boots = boots[-int(cfg.get("keep_boots") or 1):]
    hist["boots"] = boots
    save_boot_history(hist, history_path)    # before any verdict: the
    # history is the evidence, and the next thing that happens may be a hard reset.

    rescue = load_rescue_lock(rescue_path)
    tripped, count, span = boot_storm(boots, cfg)
    newest = int(boots[-1]["started_epoch"]) if boots else 0
    if tripped and isinstance(hist.get("storm_at"), int) and newest <= hist["storm_at"]:
        # This exact row of boots was judged before. If the operator deleted the
        # lock, their rm has to mean something: re-arm only on a *new* boot.
        tripped = False
    if rescue is None:
        if tripped:
            rescue = {"at": now_iso, "at_epoch": now_epoch, "boots": count,
                      "span_s": span,
                      "reason": f"{count} boots in {span} s of boot time"}
            hist["storm_at"] = newest
            save_boot_history(hist, history_path)
            save_rescue_lock(rescue, rescue_path)
            log(f"warning: boot: BOOT STORM - {rescue['reason']}; rescue lock "
                f"{rescue_path}: no further automatic reboot until a human clears it")
    else:
        if not isinstance(rescue.get("at_epoch"), int):
            rescue["at_epoch"] = now_epoch
            rescue.setdefault("at", now_iso)
        last_boot = max((int(e["started_epoch"]) for e in boots), default=now_epoch)
        quiet_min = (now_epoch - last_boot) // 60
        auto = int(cfg.get("auto_clear_min") or 0)
        if auto and not tripped and quiet_min >= auto:
            try:
                os.remove(rescue_path)
                log(f"boot: rescue lock cleared after {quiet_min} min without a new "
                    f"boot (a power cycle on site is not a fault)")
            except OSError:
                pass
            rescue = None
        elif tripped:
            hist["storm_at"] = newest
            save_boot_history(hist, history_path)
            rescue["boots"] = count
            rescue["span_s"] = span
            save_rescue_lock(rescue, rescue_path)
    return {"boots": boots, "rescue": rescue, "guard_tripped": bool(tripped),
            "storm_boots": count, "storm_span_s": span, "updated": now_iso,
            "rescue_path": rescue_path}


def boot_guard_blockers(rescue, cfg=None):
    """F39: why a reboot is impossible right now ([] = clear to go)."""
    if not rescue:
        return []
    at = rescue.get("at_epoch")
    age = ("" if not isinstance(at, int)
           else " (" + humanize_secs(max(0, int(time.time()) - int(at))) + " ago)")
    return [f"boot storm detected: {rescue.get('boots', '?')} boots in "
            f"{humanize_secs(int(rescue.get('span_s') or 0))}{age}, rescue lock in "
            f"place — deleting {RESCUE_LOCK_FILE} re-enables automatic reboots"]


def render_boot_guard_html(bs, cfg=None):
    """F39: the boot history on the page — the question the F37 section could not
    answer while the policy was off ("how often has this box booted, and how long
    did each boot live?")."""
    if not bs:
        return ""
    cfg = cfg or BOOT_GUARD
    rows = []
    for e in list(reversed(bs.get("boots") or []))[-12:]:
        life = e.get("lifetime_s")
        life_html = (humanize_secs(int(life)) if isinstance(life, (int, float))
                     else "running")
        started = str(e.get("started") or "")
        cls = ' style="color:#c33"' if e.get("clock_slewed") else ""
        rows.append(f'<tr><td data-sort="{int(e.get("started_epoch") or 0)}">'
                    f'{htmllib.escape(started)}</td>'
                    f'<td class="num">{life_html}</td>'
                    f'<td class="num"{cls}>{htmllib.escape(str(e.get("boot_id") or ""))[:8]}</td></tr>')
    head = ('<table class="sortable kv" id="tbl-boot-history"><thead><tr>'
            '<th>Boot started (UTC)</th><th class="num">Lived</th>'
            '<th class="num">boot id</th></tr></thead><tbody>' + "".join(rows) + "</tbody></table>")
    bits = []
    if bs.get("rescue"):
        bits.append('<div style="font-size:11px;line-height:1.5"><b style="color:#c33">'
                    'RESCUE: boot storm</b> &mdash; '
                    + htmllib.escape(str(bs["rescue"].get("reason") or ""))
                    + ". Every automatic reboot is refused until "
                    + htmllib.escape(str(bs.get("rescue_path") or RESCUE_LOCK_FILE))
                    + " is deleted"
                    + (f" (or after {int(cfg.get('auto_clear_min') or 0)} min without a new boot)"
                       if int(cfg.get("auto_clear_min") or 0) else "") + ".</div>")
    bits.append('<div style="font-size:11px;color:#7a7;margin:4px 0">last boots of this '
                'box, newest first; <i>Lived</i> = how long that boot survived; a red '
                'boot id means its clock was still unsynchronised when it was recorded</div>')
    return "".join(bits) + head


def reboot_policy(nets, ups, temps, now_utc, net_heal=None, cfg=None, rebooter=None,
                  path=REBOOT_STATE_FILE, marker_path=REBOOT_MARKER_FILE,
                  boot_id_file=BOOT_ID_FILE, uptime_file="/proc/uptime",
                  stat_file="/proc/stat", modules_dir=KERNEL_MODULES_DIR,
                  release=None, free_mb=None, rescue=None, boot_st=None):
    """One cron-minute pass of the F37 policy. Returns the state dict, or None when
    the feature is switched off. Three jobs, in this order:

    1. classify the current boot: paired with our own marker, or unexpected;
    2. track whether an installed kernel is still waiting for a boot ("pending");
    3. when it is pending and the window is open, reboot - but only with every
       health gate, the F39 rescue gate and the budget green.

    `rescue`/`boot_st` come from boot_guard(), which runs whether or not this
    feature is armed - the boot history is the part that must never be blind."""
    cfg = cfg or REBOOT
    if not cfg.get("enable"):
        return None
    rebooter = rebooter or reboot_execute
    st = load_reboot_state(path)
    now_epoch = int(now_utc.timestamp())
    now_iso = now_utc.strftime("%Y-%m-%d %H:%M:%S UTC")
    keep_s = int(cfg.get("mark_keep_min") or 0) * 60
    reboots = [e for e in (st.get("reboots") or [])
               if isinstance(e, dict) and isinstance(e.get("at_epoch"), int)
               and now_epoch - e["at_epoch"] <= keep_s][-20:]

    # --- 1. which boot are we in? ------------------------------------------------
    bid = boot_id(boot_id_file)
    started = boot_time_utc(now_utc, uptime_file, stat_file)
    prev_bid = st.get("last_boot_id")
    if bid and prev_bid and bid != prev_bid:
        marker = load_reboot_marker(marker_path)
        at = marker.get("at_epoch")
        # Time-skew tolerant on purpose: this box has no RTC, so right after a boot
        # `now - uptime` can sit *before* the moment the marker was written. What
        # proves the pairing is "a marker that is still fresh, and it names the boot
        # we saw last" - not an arithmetic on a clock that was not set yet.
        paired = (isinstance(at, int) and now_epoch - at <= REBOOT_MARKER_MAX_AGE_S
                  and marker.get("old_boot_id") in (prev_bid, None))
        if marker and not paired and (not isinstance(at, int)
                                      or now_epoch - at > REBOOT_MARKER_MAX_AGE_S):
            log(f"reboot: stale marker from {marker.get('at')} dropped - no boot "
                f"followed it")
        if marker:
            drop_reboot_marker(marker_path)     # consumed, paired or not
        kind = str(marker.get("kind") or "planned") if paired else "unexpected"
        reason = (str(marker.get("reason") or "") if paired
                  else "boot without a reboot marker (power cycle or manual reboot)")
        boot_iso = (started.strftime("%Y-%m-%d %H:%M:%S UTC") if started else None)
        # A planned reboot is already in the state (budget bookkeeping happens
        # before the command), so the boot that follows marks that entry as seen
        # instead of adding a second one: one planned reboot costs one budget slot.
        target = None
        if paired and isinstance(at, int):
            for e in reversed(reboots):
                if e.get("at_epoch") == at and not e.get("observed"):
                    target = e
                    break
        if target is None:
            reboots.append({"at": now_iso, "at_epoch": now_epoch, "kind": kind,
                            "reason": reason, "observed": True,
                            "boot_started": boot_iso})
        else:
            target["observed"] = True
            target["boot_started"] = boot_iso
            target["seen_at"] = now_iso
        if isinstance(st.get("reboot_attempt"), dict):
            st["boot_after_attempt"] = now_iso
        log(f"reboot: {kind} boot detected ({reason})")
    if bid:
        st["last_boot_id"] = bid
    st["boot_started"] = (started.strftime("%Y-%m-%d %H:%M:%S UTC") if started else None)

    # --- 2. is a reboot pending? -------------------------------------------------
    kernels = installed_kernels(modules_dir)
    run_rel = running_kernel_release(release)
    newest = kernels[-1] if kernels else None
    pending = newest if newest and newest != run_rel else None
    if pending:
        if st.get("pending_kernel") != pending:
            st["pending_since"] = now_iso
            st["pending_since_epoch"] = now_epoch
        st["pending_kernel"] = pending
    elif st.get("pending_kernel"):
        log(f"reboot: running kernel {run_rel} is the installed one again - pending "
            f"cleared")
        st["pending_kernel"] = None
        st["pending_since"] = None
        st["pending_since_epoch"] = None
    st["running_kernel"] = run_rel or None
    st["installed_kernel"] = newest

    # --- 2b. did the last reboot for this kernel change anything? ---------------
    # /lib/modules can be newer than the image the bootloader actually picks up
    # (a kernel package that updated the modules but not /boot, a read-only boot
    # partition). Such a kernel stays "pending" forever, and a policy that keeps
    # rebooting for it loops until its window closes. So: once a reboot for this
    # exact kernel has been followed by a boot that still runs the old one, the
    # policy stops and says a human has to fix the boot side.
    attempt = st.get("reboot_attempt")
    if (isinstance(attempt, dict) and attempt.get("kernel") == pending
            and st.get("boot_after_attempt")
            and attempt.get("running") == (run_rel or "")):
        st["reboot_no_effect"] = pending
        log(f"warning: reboot: the reboot for {pending} changed nothing - the box "
            f"still runs {run_rel}: the boot side never picked it up, no further "
            "reboot for this kernel")
    elif st.get("reboot_no_effect") and st["reboot_no_effect"] != pending:
        st["reboot_no_effect"] = None      # a different kernel is installed now
    if not pending:
        st["reboot_no_effect"] = None
        st["reboot_attempt"] = None
        st["boot_after_attempt"] = None

    # --- 3. may we reboot? -------------------------------------------------------
    st["window"] = window_label(cfg)
    st["window_open"] = bool(pending and reboot_window_open(now_utc, cfg))
    st["next_window"] = None
    st["blockers"] = []
    if pending and not st["window_open"]:
        st["next_window"] = next_window_start(now_utc, cfg).strftime(
            "%Y-%m-%d %H:%M UTC")
    elif pending:
        blockers = (reboot_blockers(nets, ups, temps, now_utc, cfg, net_heal, free_mb)
                    + reboot_budget_blockers(st, now_utc, cfg)
                    + boot_guard_blockers(rescue, BOOT_GUARD))
        if st.get("reboot_no_effect") == pending:
            blockers.insert(0, f"a reboot for {pending} already changed nothing - "
                               "the boot side did not pick it up, needs a human")
        st["blockers"] = blockers
        decision = ("blocked: " + "; ".join(blockers)) if blockers \
            else f"rebooting for kernel {pending}"
        # one line per change plus an hourly reminder: a gate that stays red has to
        # show up in the log without flooding it every minute
        if (decision != st.get("last_decision")
                or now_epoch - int(st.get("last_decision_epoch") or 0) >= 3600):
            log(f"reboot: {decision}")
            st["last_decision"] = decision
            st["last_decision_epoch"] = now_epoch
        if not blockers:
            # What this reboot was for, on disk before the command: the next boot
            # compares its own running kernel against this, and a reboot that
            # changed nothing is never repeated (2b above). Only for a real
            # reboot - a dry-run must not leave an attempt behind that the next
            # boot would read as an ineffective reboot and block itself on.
            if not cfg.get("dry_run"):
                st["reboot_attempt"] = {"kernel": pending, "at_epoch": now_epoch,
                                        "running": run_rel or ""}
            st["reboots"] = reboots
            st["updated"] = now_iso
            save_reboot_state(st, path)     # the page must say why it went down
            rebooter(f"pending kernel {pending} (installed "
                     f"{st.get('pending_since')})", kind="policy", rescue=rescue)
            # reboot_execute keeps its own copy of the state: it adds the budget
            # entry there, and that file version wins from here on.
            st = load_reboot_state(path)
            reboots = [e for e in (st.get("reboots") or []) if isinstance(e, dict)]
    st["reboots"] = reboots
    st["updated"] = now_iso
    save_reboot_state(st, path)
    return st


def _reboot_recent(st, now_utc, cfg=None):
    """F37: reboot entries still worth showing (inside the keep window)."""
    cfg = cfg or REBOOT
    cutoff = int(now_utc.timestamp()) - int(cfg.get("mark_keep_min") or 0) * 60
    return [e for e in (st or {}).get("reboots") or []
            if isinstance(e, dict) and isinstance(e.get("at_epoch"), int)
            and e["at_epoch"] >= cutoff]


def reboot_tag(st, now_utc, cfg=None, rescue=None):
    """F37: short ok-line tag, or None when there is nothing to report."""
    if not st and not rescue:
        return None
    cfg = cfg or REBOOT
    now_epoch = int(now_utc.timestamp())
    bits = []
    if rescue:
        bits.append(f"RESCUE: boot storm ({rescue.get('boots', '?')} boots in "
                    f"{humanize_secs(int(rescue.get('span_s') or 0))}) - no reboot")
    if not st:
        return "reboot-policy " + " | ".join(bits)
    recent = _reboot_recent(st, now_utc, cfg)
    unexpected = [e for e in recent if e.get("kind") == "unexpected"]
    if unexpected:
        bits.append("BOOT UNEXPECTED " + humanize_secs(
            now_epoch - int(unexpected[-1].get("at_epoch") or 0)) + " ago")
    pending = st.get("pending_kernel")
    if pending:
        since = st.get("pending_since_epoch")
        age = (" " + humanize_secs(now_epoch - int(since))
               if isinstance(since, int) else "")
        if st.get("blockers"):
            state = "blocked: " + "; ".join(st["blockers"])
        elif st.get("window_open"):
            state = f"window {st.get('window')}"
        else:
            state = "next window " + str(st.get("next_window") or "?")
        bits.append(f"reboot pending (kernel {pending},{age}) -> {state}"
                    + (" [dry-run]" if cfg.get("dry_run") else ""))
    else:
        planned = [e for e in recent if e.get("kind") != "unexpected"]
        if planned:
            bits.append(f"reboot {planned[-1].get('kind')} " + humanize_secs(
                now_epoch - int(planned[-1].get("at_epoch") or 0)) + " ago")
    if not bits:
        return None
    return "reboot-policy " + " | ".join(bits)


def render_reboot_html(st, now_utc, cfg=None, boot_st=None):
    """F37: policy block on the page: what the policy is, what is pending, what
    blocked it, and every boot the engine saw. Shown whenever the feature is on -
    an operator looking at this page wants to find the policy itself, not only an
    incident. `boot_st` (F39) is shown here too, because "what does this box do on
    its own" is the same question with or without F37 armed."""
    if not st and not boot_st:
        return ""
    cfg = cfg or REBOOT
    now_epoch = int(now_utc.timestamp())
    facts = []
    if st:
        mode = "dry-run (a reboot is only announced)" if cfg.get("dry_run") else "armed"
        facts.append(("Policy", f"window {st.get('window') or window_label(cfg)}, max "
                                f"{int(cfg.get('max_per_week') or 0)}/week, min interval "
                                f"{int(cfg.get('min_interval_h') or 0)} h, mode {mode}"))
        facts.append(("Never shutdown", "refused by sudoers, by this engine and by the "
                                        "test suite"))
        facts.append(("Reserved address",
                      htmllib.escape(str(cfg.get("reserved_v4") or ""))
                      + ("" if cfg.get("reserved_v4") else " — not configured, reboot refused")))
        facts.append(("Next reboot", render_reboot_span(next_reboot_at(st, now_utc, cfg,
                                                                       (boot_st or {}).get("rescue")))))
        pending = st.get("pending_kernel")
        if pending:
            facts.append(("Pending kernel",
                          '<b style="color:#c60">Reboot pending:</b> running kernel '
                          + htmllib.escape(str(st.get("running_kernel") or "?"))
                          + ", installed " + htmllib.escape(pending)
                          + " (since " + htmllib.escape(str(st.get("pending_since") or "?"))
                          + ")"))
            if st.get("blockers"):
                facts.append(("Blocked by", htmllib.escape("; ".join(st["blockers"]))))
            elif not st.get("window_open"):
                facts.append(("Waiting for", "the window, next: "
                                            + htmllib.escape(str(st.get("next_window") or "?"))))
        elif st.get("running_kernel"):
            facts.append(("Kernel", htmllib.escape(str(st["running_kernel"]))
                                     + " is the installed one - nothing pending"))
    if boot_st:
        bg = BOOT_GUARD
        guard = ("<b style=\"color:#c33\">RESCUE — boot storm</b>"
                 if boot_st.get("rescue") else
                 f"armed: {int(bg.get('min_boots') or 0)} boots within "
                 f"{int(bg.get('window_min') or 0)} min of boot time lock the box")
        facts.append(("Boot guard (F39)", guard))
    rows = ('<div style="font-size:11px;line-height:1.5"><table class="kv">\n'
            + "".join(f"<tr><th>{k}</th><td>{v}</td></tr>\n" for k, v in facts)
            + "</table>")
    recent = _reboot_recent(st, now_utc, cfg)[-6:] if st else []
    if recent:
        # F38: the boots this engine saw as a real table - during the 2026-12-02
        # storm a prose list was exactly what could not be compared minute by minute.
        trs = []
        for e in reversed(recent):
            age = humanize_secs(now_epoch - int(e.get("at_epoch") or 0))
            at = int(e["at_epoch"])
            kind = str(e.get("kind") or "?")
            at_html = (f'{datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")} '
                       f'<span style="color:#7a7">({age} ago)</span>')
            cls = ' style="color:#c33"' if kind == "unexpected" else ""
            trs.append(
                f'<tr><td data-sort="{at}">{at_html}</td>'
                f'<td data-sort="{kind.lower()}"{cls}>{htmllib.escape(kind)}</td>'
                f'<td data-sort="{str(e.get("reason") or "").lower()}">'
                f'{htmllib.escape(str(e.get("reason") or ""))}</td>'
                f'<td class="num" data-sort="0">'
                + (f"rc={e['rc']}" if isinstance(e.get("rc"), int)
                   else ("seen" if e.get("observed") else "&mdash;")) + "</td>"
                f'<td class="num">{htmllib.escape(str(e.get("boot_started") or ""))}</td></tr>')
        rows += ('<h4 style="margin:10px 0 4px;color:#9f9;font-size:12px;font-weight:normal">'
                 'Boots this engine saw</h4>\n<table class="sortable kv" id="tbl-boots">'
                 '<thead><tr><th>When (UTC)</th><th>Kind</th><th>Reason</th>'
                 '<th class="num">rc</th><th class="num">Boot started</th></tr></thead><tbody>'
                 + "".join(trs) + "</tbody></table>")
    return rows + "</div>"


# ---------------------------------------------------------------------------
# F41: where this box gets its packages from. The box has no internet of its own;
# while it stands at the site it reaches one apt-cacher-ng through the Hamnet
# (plan DK0MAV-Apt-Cache-Hamnet-Plan-F41.md). The selector
# (deploy/meshbox-apt-proxy-select.sh, run inside the maintenance window) writes
# apt-proxy.json; the engine only reads it — it never probes a proxy itself, so a
# minute of cron time is never spent on the radio link.
APT_PROXY_STATE_FILE = os.path.join(STATE_DIR, "apt-proxy.json")
# Which machine stands behind which address is box-specific identity, so it comes from
# box-config.json ("apt_source_names": { "<address>": "<display name>" }) and not from
# this file: the repo carries the mechanism, the addresses and machine names stay on the
# box (and in the plan on the NAS). Absent = the page shows the bare address, which is
# still the answer to "where do my packages come from?".
APT_SOURCE_NAMES = (_BOX.get("apt_source_names")
                    if isinstance(_BOX.get("apt_source_names"), dict) else {})
# apt verifies InRelease against Check-Valid-Until (Debian default: 10 days for the
# Release, but the archive stays usable far longer); at 40 days without a successful
# update the signatures start expiring — that is the point where silence becomes a
# broken window, so the page starts shouting there.
APT_INDEX_WARN_DAYS = 40
# F48: sidecar of the last MANUAL probe (the POST /apt-probe button, served by
# meshbox-apt-probe.py on loopback port 8091). Deliberately a separate file and
# a separate line on the page: apt-proxy.json is the window run's selection
# book, and a Sunday-afternoon probe must not rewrite it. Lives under /run:
# reboot clears it, which is honest ("no manual probe yet").
APT_MANUAL_PROBE_FILE = "/run/meshbox/apt-probe-manual.json"
# Once-per-timestamp cron-log marker (dot file, same idea as .keymap-last):
# "who checked the radio path" stays visible in the log without re-shouting
# the same probe every minute.
APT_MANUAL_SEEN_FILE = os.path.join(STATE_DIR, ".apt-probe-manual-seen")
# The button only makes sense where the box really has the F41 mechanism. On
# the cache host itself (raspi-sdr: no candidate file, no selector) the page
# omits it instead of offering a button that can only fail.
APT_CANDIDATES_FILE = "/etc/meshbox/apt-proxy.conf"


def load_apt_proxy_state(path=APT_PROXY_STATE_FILE):
    """F41: {} when there is no record yet (missing/corrupt file). The section is kept
    in that case: "the selector has never run" is exactly what the page has to say,
    not a hole in the layout (the 2026-12-02 lesson — see the F39 plan)."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def load_apt_manual_probe(path=APT_MANUAL_PROBE_FILE):
    """F48: the sidecar of the last manual probe; {} when there is none yet (missing
    or corrupt file). Same loader discipline as load_apt_proxy_state."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def apt_probed_age(when, now_utc):
    """F48: age text for a selector/probe stamp like 2026-12-07T23:55:03Z. The
    probes themselves are only as fresh as the run that made them — between
    windows that is a fact worth showing, so "probed 2 d ago" rides along.
    Returns '' for anything unreadable (never invent an age)."""
    s = str(when or "").strip()
    try:
        then = datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return ""
    return humanize_secs(max(0, int((now_utc - then).total_seconds()))) + " ago"


def apt_probe_mark_html(p, timeout_s=3):
    """F48: one candidate probe as HTML — `host:port OK 31 ms` (green) or
    `host:port NOK (timeout 3.0 s)` / `NOK (refused)` (red, bold). The error
    class is the whole point: timeout says "radio path dead?", refused says
    "the port-forward or the daemon is gone". Pre-F48 records (schema 1) have
    reachable null for skipped candidates and no error/latency fields — those
    keep the old `not probed` wording until a schema-2 run overwrites them."""
    hp = f"{htmllib.escape(str(p.get('host') or '?'))}:{p.get('port') or '?'}"
    reach = p.get("reachable")
    if reach is None:
        return f"{hp} not probed"
    if reach:
        ms = p.get("latency_ms")
        txt = f"{hp} OK {int(ms)} ms" if isinstance(ms, (int, float)) else f"{hp} OK"
        if p.get("error"):        # e.g. "no http response": port alive, service mute
            txt += f" ({htmllib.escape(str(p['error']))})"
        return f'<span style="color:#7f7">{txt}</span>'
    err = str(p.get("error") or "")
    if err == "timeout" and isinstance(timeout_s, (int, float)):
        detail = f"timeout {float(timeout_s):.1f} s"
    else:
        detail = err or "unreachable"
    return f'<b style="color:#c33">{hp} NOK ({htmllib.escape(detail)})</b>'


def apt_manual_probe_tag(manual):
    """F48: cron-log tag exactly once per NEW manual probe (audit trail: who
    checked the radio path and what it said). Identity is probed_utc; a dot
    file in STATE_DIR remembers what we logged last (the sidecar under /run
    vanishes on reboot — the marker then simply fires again, which is fine)."""
    when = str(manual.get("probed_utc") or "") if manual else ""
    if not when or not manual.get("probes"):
        return None
    try:
        with open(APT_MANUAL_SEEN_FILE, encoding="utf-8") as f:
            if f.read().strip() == when:
                return None
    except OSError:
        pass
    bits = []
    for p in manual.get("probes") or []:
        if not isinstance(p, dict):
            continue
        hp = f"{p.get('host')}:{p.get('port')}"
        if p.get("reachable"):
            bits.append(hp + " ok")
        else:
            bits.append(f"{hp} NOK ({p.get('error') or '?'})")
    try:
        tmp = APT_MANUAL_SEEN_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(when)
        os.replace(tmp, APT_MANUAL_SEEN_FILE)
    except OSError:
        pass
    return "apt-probe manual " + when + (": " + " | ".join(bits) if bits else "")


def apt_index_age_days(index_date, now_utc):
    """F41: days between an apt index stamp and now. The selector writes the compact
    `20261206' (the YYYYMMDD form apt itself uses in Release filenames), but a
    hand-edited state file with `2026-12-06' is read too. None for anything
    unreadable: an unknown age must never look like a fresh one."""
    s = str(index_date or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        parts = s.split("-")
    elif len(s) >= 8 and s[:8].isdigit():
        parts = [s[:4], s[4:6], s[6:8]]
    else:
        return None
    try:
        then = datetime(int(parts[0]), int(parts[1]), int(parts[2]), tzinfo=timezone.utc)
    except ValueError:
        return None
    return (now_utc - then).days


# F48: button + status line under the package-source table. Deliberately the
# KEYMAP_JS shape (single-flight, cooldown refusals, result label) — the probe
# service answers synchronously with the full --json object, so the visitor
# sees the fresh numbers without waiting for the next page regeneration.
APT_PROBE_JS = """
<script>
(function () {
    var btn = document.getElementById('apt-probe-btn');
    if (!btn) return;
    btn.onclick = function () {
        var msg = document.getElementById('apt-probe-msg');
        msg.textContent = 'probing \\u2026';
        btn.disabled = true;
        fetch('/apt-probe', {method: 'POST', body: ''})
          .then(function (r) {
              return r.json().then(function (d) { return [r.status, d]; },
                                    function () { return [0, {}]; });
          })
          .then(function (rd) {
              var d = rd[1];
              if (d.probes) {
                  msg.textContent = 'probed \\u2014 ' + d.probes.map(function (p) {
                      return p.host + ' ' + (p.reachable
                          ? 'ok ' + p.latency_ms + ' ms'
                          : 'NOK (' + (p.error || '?') + ')');
                  }).join(' \\u00b7 ');
              } else if (d.skipped) msg.textContent = 'skipped: ' + (d.reason || 'cooldown');
              else msg.textContent = 'error: ' + (d.error || 'unknown (HTTP ' + rd[0] + ')');
              btn.disabled = false;
          })
          .catch(function (e) { msg.textContent = 'error: ' + e; btn.disabled = false; });
    };
})();
</script>"""


def render_apt_source_html(st, now_utc, manual=None,
                           candidates_file=APT_CANDIDATES_FILE):
    """F41: the package-source block. Three questions, in the order they are asked
    when an update fails: which candidate is active, when did the window last run,
    and how old is the index that resulted. F48 adds the full probe picture
    (every candidate OK/NOK + ms, never "not probed") and the manual probe line
    + button — the button is only rendered where the box really has the F41
    candidate file, and it can only probe (see meshbox-apt-probe.py)."""
    # F50: the probe posts to a write endpoint, so it is admin-area only.
    button = admin_only('<div style="margin-top:4px"><button id="apt-probe-btn" class="tbtn">'
                        'Probe candidates now</button> <span id="apt-probe-msg" '
                        'style="color:#888;font-size:11px"></span></div>'
                        + APT_PROBE_JS) if os.path.isfile(candidates_file) else ""
    if not st:
        return ('<div class="none">no package-source record yet '
                '(run meshbox-apt-proxy-select.sh in the window)</div>' + button)
    facts = []
    host = str(st.get("host") or "")
    port = st.get("port")
    sel = str(st.get("selected") or (f"{host}:{port}" if host else ""))
    name = APT_SOURCE_NAMES.get(host)
    via = f" &rarr; {htmllib.escape(name)}" if name else ""
    if st.get("reachable"):
        state = f"ok{via}"
    else:
        state = ('<b style="color:#c33">no candidate reachable</b>'
                 + (f" &mdash; {htmllib.escape(sel)} stays configured" if sel
                    else " &mdash; apt would go direct"))
    facts.append(("Package source", state))
    facts.append(("Address", htmllib.escape(sel or "(none)")))
    when = st.get("selected_utc")
    epoch = st.get("selected_epoch")
    if isinstance(epoch, int):
        when = f"{when} ({humanize_secs(int(now_utc.timestamp()) - epoch)} ago)"
    facts.append(("Selected", htmllib.escape(str(when or "never"))))
    # F42: the honest answer to "when is the next apt contact" — F41 decided the
    # selector runs only inside the maintenance window, so the page shows THAT
    # slot (static config, live countdown) instead of inventing a schedule.
    facts.append(("Maintenance window", apt_window_tag(now_utc)))
    idx = st.get("index_date")
    age = apt_index_age_days(idx, now_utc)
    if age is None:
        facts.append(("Index", htmllib.escape(str(idx or "-")) + " (age unknown)"))
    elif age > APT_INDEX_WARN_DAYS:
        facts.append(("Index", f'<b style="color:#c33">{age} d old</b> '
                               f'(since {htmllib.escape(str(idx))}) &mdash; signatures '
                               f'start expiring'))
    else:
        facts.append(("Index", f"{age} d old (since {htmllib.escape(str(idx))})"))
    if st.get("cache_free_mb") is not None:
        try:
            free = f"{int(st['cache_free_mb']) / 1024:.1f} GB"
        except (TypeError, ValueError):
            free = str(st["cache_free_mb"])
        facts.append(("Cache disk", htmllib.escape(free) + " free on "
                                                + htmllib.escape(str(st.get("cache_host")
                                                                    or "cache host"))))
    # F48: every candidate carries its own verdict now — selection short-circuit
    # is gone, so a dead radio path is visible next to the living LAN one. The
    # age of the probe facts is its own truth (probed_utc), shown alongside.
    probes = [p for p in (st.get("probes") or []) if isinstance(p, dict)]
    if probes:
        tmo = st.get("probe_timeout_s")
        bits = [apt_probe_mark_html(p, tmo if isinstance(tmo, (int, float)) else 3)
                for p in probes]
        facts.append(("Candidates", " &middot; ".join(bits)))
        probed = apt_probed_age(st.get("probed_utc"), now_utc)
        if probed:
            facts.append(("Probed", htmllib.escape(probed)))
    # F48: the manual probe line — separate from the selection book on purpose
    # ("last selection" is the window's, "manual probe" is whoever clicked).
    manual = manual or {}
    mprobes = [p for p in (manual.get("probes") or []) if isinstance(p, dict)]
    if mprobes:
        tmo = manual.get("probe_timeout_s")
        bits = [apt_probe_mark_html(p, tmo if isinstance(tmo, (int, float)) else 3)
                for p in mprobes]
        stamp = htmllib.escape(str(manual.get("probed_utc") or "?"))
        probed = apt_probed_age(manual.get("probed_utc"), now_utc)
        if probed:
            stamp += " (" + htmllib.escape(probed) + ")"
        facts.append(("Manual probe", stamp + "<br>" + " &middot; ".join(bits)))
    else:
        facts.append(("Manual probe", "none yet"))
    return ('<div style="font-size:11px;line-height:1.5"><table class="kv">\n'
            + "".join(f"<tr><th>{k}</th><td>{v}</td></tr>\n" for k, v in facts)
            + "</table>" + button + "</div>")


def apt_source_tag(st, now_utc):
    """F41: short ok-line tag — only when something needs attention. A working
    source is quiet, like the reboot policy."""
    if not st:
        return None
    bits = []
    if not st.get("reachable"):
        bits.append("package source unreachable"
                    + (f" (kept {st['selected']})" if st.get("selected") else ""))
    age = apt_index_age_days(st.get("index_date"), now_utc)
    if age is not None and age > APT_INDEX_WARN_DAYS:
        bits.append(f"apt index {age} d old")
    if not bits:
        return None
    return "apt " + " | ".join(bits)


def apt_window_tag(now_utc):
    """F42: the static-hint line for the manual apt window. F41's design says the
    selector runs INSIDE the maintenance window and never on a timer — so there is
    no scheduled next contact to compute, only the configured window slot. The page
    states that slot and counts down to it; if the window is open right now it says
    so instead of pointing at next week."""
    if reboot_window_open(now_utc):
        start = last_window_start(now_utc)
        return (f"{htmllib.escape(window_label())} &mdash; <b>open now</b> "
                f"(started {humanize_secs(int((now_utc - start).total_seconds()))} ago)")
    nxt = next_window_start(now_utc)
    return (f"{htmllib.escape(window_label())} &mdash; next "
            f"{htmllib.escape(nxt.strftime('%Y-%m-%d %H:%M UTC'))} "
            f"({humanize_secs(int((nxt - now_utc).total_seconds()))} ahead)")


# ---------------------------------------------------------------------------
# Operating system (F42)
#
# The facts nobody else on the page owns: which distro and kernel this box runs,
# what hardware it is, memory/load, systemd health, the last dpkg action, and how
# many updates the (F41) index says are waiting. Everything is read LOCALLY — the
# F41 rule stands: the engine never touches the network in a cron minute. The
# one real command (apt list --upgradable) reads only the local index; it is a
# process worth caching, so the count is recomputed at most every TTL and served
# from os-facts.json in between (the keymap-update pattern, one step smaller).
# Uptime/Started lives in the header table (F38), zones/NTP in Clock & NTP,
# temperatures in F25, disks in Storage F19 — deliberately not repeated here.
OS_APT_COUNT_TTL_S = 1800        # recount upgradable packages at most every 30 min
OS_STATE_FILE = os.path.join(STATE_DIR, "os-facts.json")
DPKG_LOG = "/var/log/dpkg.log"


def dpkg_last_action(path=DPKG_LOG):
    """Last 'status installed' line of dpkg.log -> (stamp, package, version).
    Only the file tail is read (logrotate keeps it small anyway); no file or no
    such line -> None, and the row is simply omitted."""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 65536))
            tail = f.read().decode("utf-8", "replace")
    except OSError:
        return None
    hit = None
    for ln in tail.splitlines():
        m = re.match(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) status installed (\S+) (\S+)",
                     ln)
        if m:
            hit = m.groups()
    return hit


def load_os_facts():
    """Best-effort OS/hardware/systemd facts for the F42 block. Every key is
    individually optional (a dev box has no /proc/device-tree, a minimal systemd
    box no is-system-running); {} only when literally nothing could be read,
    which switches the section off like the other None switches."""
    facts = {}
    try:
        with open("/etc/os-release", encoding="utf-8") as f:
            for ln in f:
                ln = ln.strip()
                if ln.startswith("PRETTY_NAME="):
                    facts["os_pretty"] = ln.split("=", 1)[1].strip('"')
                    break
    except OSError:
        pass
    try:
        u = os.uname()
        facts["kernel"], facts["arch"] = u.release, u.machine
    except OSError:
        pass
    try:
        with open("/proc/device-tree/model", "rb") as f:
            facts["model"] = f.read().decode("utf-8", "replace").strip("\x00").strip()
    except OSError:
        pass
    try:
        with open("/proc/meminfo", encoding="utf-8") as f:
            for ln in f:
                key = ln.split(":", 1)[0]
                if key in ("MemTotal", "MemAvailable"):
                    facts["mem_" + key.lower() + "_kb"] = int(ln.split()[-2])
                if facts.get("mem_memtotal_kb") and facts.get("mem_memavailable_kb"):
                    break
    except (OSError, ValueError):
        pass
    try:
        parts = open("/proc/loadavg", encoding="utf-8").read().split()
        facts["load"] = (parts[0], parts[1], parts[2])
    except (OSError, IndexError):
        pass
    # systemctl may be absent or answer rc!=1 words (degraded) — stdout is the
    # fact either way, so the return code is deliberately ignored (style of the
    # timedatectl/vcgencmd reads above).
    try:
        out = subprocess.run(["systemctl", "is-system-running"], capture_output=True,
                             text=True, timeout=5).stdout.strip()
        if out:
            facts["system_state"] = out
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        out = subprocess.run(["systemctl", "list-units", "--failed", "--no-legend",
                              "--no-pager"], capture_output=True, text=True, timeout=5).stdout
        facts["failed_units"] = sum(1 for ln in out.splitlines() if ln.strip())
    except (OSError, subprocess.SubprocessError):
        pass
    last = dpkg_last_action()
    if last:
        facts["dpkg_last"] = last
    return facts


def apt_upgradable_state(now_utc, path=OS_STATE_FILE, ttl=OS_APT_COUNT_TTL_S,
                        runner=None):
    """F42: count of upgradable packages per the LOCAL apt index (apt list does
    not fetch — the radio link stays out of this, as always). The count is kept
    in a tiny state file and reused while it is younger than the TTL, so cron
    minutes run apt at most once per TTL. A failing apt list keeps the previous
    count (its age is always rendered, so a stale number never lies)."""
    run = runner or subprocess.run
    cached = None
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get("count"), int):
            cached = d
    except (OSError, ValueError):
        pass

    def _fresh(d):
        return (isinstance(d, dict) and isinstance(d.get("counted_epoch"), int)
                and int(now_utc.timestamp()) - d["counted_epoch"] < ttl)

    if _fresh(cached):
        return cached
    try:
        res = run(["apt", "list", "--upgradable"], capture_output=True, text=True,
                  timeout=60, env={**os.environ, "LC_ALL": "C"})
        if getattr(res, "returncode", 0) != 0 and not getattr(res, "stdout", ""):
            raise subprocess.SubprocessError(f"rc={getattr(res, 'returncode', '?')}")
        new = {"count": sum(1 for ln in res.stdout.splitlines() if "[upgradable" in ln),
               "counted_utc": now_utc.strftime("%Y-%m-%d %H:%M UTC"),
               "counted_epoch": int(now_utc.timestamp())}
        try:
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(new, f)
            os.replace(tmp, path)
        except OSError as e:
            log(f"warning: cannot write {path}: {e}")
        return new
    except (OSError, subprocess.SubprocessError, AttributeError) as e:
        log(f"warning: apt list --upgradable failed: {e}")
        return cached


def render_os_html(facts, apt_cnt, apt_st, now_utc):
    """F42: the operating-system block, kv-table style like the package-source
    block next to it (one question chain: what runs here → what is pending →
    where would it come from)."""
    if not facts:
        return '<div class="none">no OS facts readable</div>'
    rows = []
    if facts.get("os_pretty"):
        rows.append(("Operating system", htmllib.escape(str(facts["os_pretty"]))))
    if facts.get("kernel"):
        arch = f" ({htmllib.escape(str(facts['arch']))})" if facts.get("arch") else ""
        rows.append(("Kernel", htmllib.escape(str(facts["kernel"])) + arch))
    if facts.get("model"):
        rows.append(("Hardware", htmllib.escape(str(facts["model"]))))
    tot, avail = facts.get("mem_memtotal_kb"), facts.get("mem_memavailable_kb")
    if tot and avail is not None:
        rows.append(("Memory", f"{_human_bytes(int(avail) * 1024)} available of "
                               f"{_human_bytes(int(tot) * 1024)}"))
    if facts.get("load"):
        rows.append(("Load 1/5/15 min", " / ".join(htmllib.escape(str(x))
                                                   for x in facts["load"])))
    state, failed = facts.get("system_state"), facts.get("failed_units")
    if state is not None or failed is not None:
        bad = (failed or 0) > 0 or state == "degraded"
        tail = f" &middot; {int(failed)} failed unit(s)" if failed is not None else ""
        val = htmllib.escape(str(state or "unknown")) + tail
        if bad:
            val = f'<b style="color:#c33">{val}</b>'
        rows.append(("Services", val))
    if apt_cnt is not None or facts:
        # open updates: the counter's whole point is read together with the F41
        # index date, so both stamps appear on one row.
        c = apt_cnt.get("count") if isinstance(apt_cnt, dict) else None
        bits = []
        idx = (apt_st or {}).get("index_date")
        if idx:
            bits.append(f"index {htmllib.escape(str(idx))}")
        if isinstance(apt_cnt, dict) and apt_cnt.get("counted_utc"):
            ago = humanize_secs(max(0, int(now_utc.timestamp())
                                    - int(apt_cnt.get("counted_epoch") or 0)))
            bits.append(f"counted {htmllib.escape(str(apt_cnt['counted_utc']))} "
                        f"({ago} ago)")
        stamp = f" ({', '.join(bits)})" if bits else ""
        if c is None:
            val = '<b style="color:#c33">unknown (apt list failed)</b>' + stamp
        else:
            val = ("none" if c == 0 else f"{c} package(s)") + stamp
            if c > 0 and int(now_utc.timestamp()) \
                    - int(apt_cnt.get("counted_epoch") or 0) >= 2 * OS_APT_COUNT_TTL_S:
                val = f'<b style="color:#c33">{val}</b>'  # older than 2 TTLs: apt kept failing
        rows.append(("Open updates", val))
    last = facts.get("dpkg_last")
    if last:
        stamp, pkg, ver = last
        rows.append(("Last package action", f"{htmllib.escape(str(stamp))} &mdash; "
                                            f"{htmllib.escape(str(pkg))} {htmllib.escape(str(ver))}"))
    return ('<div style="font-size:11px;line-height:1.5"><table class="kv">\n'
            + "".join(f"<tr><th>{k}</th><td>{v}</td></tr>\n" for k, v in rows)
            + "</table></div>")


# --------------------------------------------------------------------------- F47
# The F44 backup mirror, on the page. The mirror script writes its manifest on the
# SOURCE side (/var/lib/meshcore/mirror-latest.json) exactly so that the question
# „is there a bootable copy of this box, when was it made, and is it proven" can be
# answered without mounting the stick — so this block is one JSON read per cron
# minute, no mounting, no subprocess.
#
# What must never reach this public page: the UUIDs and PARTUUIDs inside that
# manifest. They identify our media (the F41 privacy rule); the page shows dates,
# ages, sizes, durations and verdicts, nothing that names this station's hardware.
MIRROR_MANIFEST_FILE = (_BOX["mirror_manifest_file"]
                        if isinstance(_BOX.get("mirror_manifest_file"), str)
                        else os.path.join(STATE_DIR, "mirror-latest.json"))
MIRROR_SCRIPT_FILE = (_BOX["mirror_script"]
                      if isinstance(_BOX.get("mirror_script"), str)
                      else "/usr/local/bin/meshbox-mirror.sh")
# The timer runs weekly with up to 30 min of jitter; more than 8 days without a run
# means the timer is not firing. A backup that quietly stopped is the real failure
# mode, so that is the case this row has to shout about.
MIRROR_STALE_S = 8 * 24 * 3600


def load_mirror_manifest(path=None, marker=None):
    """F47: the F44 manifest, or None when this box has no mirror to talk about.

    No script and no manifest => None: a box without a target stick shows no block at
    all on the box that has no target stick. Script installed but no manifest => {"never_run": True}: a
    mechanism that exists but never ran must be visible, not absent (the F41 lesson).
    Unreadable/corrupt manifest => same, because „no verdict" beats a stale verdict.
    """
    path = path or MIRROR_MANIFEST_FILE
    marker = marker or MIRROR_SCRIPT_FILE
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {"never_run": True} if os.path.exists(marker) else None


def render_mirror_html(st, now_utc):
    """F47: kv rows for the backup mirror — age, verdict, cost, what was copied."""
    if st.get("never_run"):
        return ('<div style="font-size:11px;line-height:1.5"><table class="kv">\n'
                '<tr><th>Mirror</th><td><b style="color:#c33">installed, never run</b>'
                ' &mdash; no manifest, so nothing has been copied yet</td></tr>\n'
                '</table></div>')
    now_epoch = int(now_utc.timestamp())
    epoch = st.get("epoch")
    epoch = int(epoch) if isinstance(epoch, (int, float)) and epoch else None
    age = max(0, now_epoch - epoch) if epoch else None
    rows = []

    if age is None:
        rows.append(("Last run", '<b style="color:#c33">unknown (manifest has no stamp)</b>'))
    else:
        stamp = datetime.fromtimestamp(epoch, timezone.utc).strftime(RB_ISO)
        val = f"{htmllib.escape(stamp)} ({humanize_secs(age)} ago)"
        if age > MIRROR_STALE_S:
            val = (f'<b style="color:#c33">STALE: no mirror run for {humanize_secs(age)}</b>'
                   f" &mdash; last was {htmllib.escape(stamp)}")
        rows.append(("Last run", val))

    ok = st.get("ok")
    if ok is True:
        rows.append(("Verdict", "copy complete, both file systems clean, boot chain present"))
    else:
        detail = str(st.get("detail") or "no detail recorded")[:200]
        rows.append(("Verdict", f'<b style="color:#c33">FAILED</b> &mdash; '
                                f"{htmllib.escape(detail)}"))

    dur = st.get("durations_s")
    if isinstance(dur, dict):
        total = dur.get("total")
        bits = [f"{k} {humanize_secs(int(v))}" for k, v in sorted(dur.items())
                if k != "total" and isinstance(v, (int, float))]
        if isinstance(total, (int, float)):
            val = humanize_secs(int(total))
            if bits:
                val += f" ({', '.join(bits)})"
            rows.append(("Duration of that run", val))

    src = st.get("source")
    if isinstance(src, dict):
        bits = []
        used = src.get("root_used_bytes")
        if isinstance(used, (int, float)):
            bits.append(f"{_human_bytes(int(used))} from the running system")
        pkgs = src.get("packages_installed")
        if isinstance(pkgs, int) and pkgs:
            bits.append(f"{pkgs} packages recorded")
        if bits:
            rows.append(("Copied", " &mdash; ".join(bits)))

    tgt = st.get("target")
    if isinstance(tgt, dict):
        rb = tgt.get("root_bytes")
        if isinstance(rb, (int, float)):
            rows.append(("Mirror volume", f"{_human_bytes(int(rb))} "
                                          "(stays unmounted between runs)"))

    fs = st.get("fsck")
    if isinstance(fs, dict):
        rrc, brc = fs.get("root_rc"), fs.get("boot_rc")
        val = (f"clean (root rc={htmllib.escape(str(rrc))}, boot rc={htmllib.escape(str(brc))})"
               if fs.get("ok") else
               f'<b style="color:#c33">check failed (root rc={htmllib.escape(str(rrc))}, '
               f'boot rc={htmllib.escape(str(brc))})</b>')
        rows.append(("File systems after umount", val))

    rs = st.get("rsync")
    if isinstance(rs, dict) and rs.get("passes"):
        passes = [str(p) for p in rs["passes"]]
        odd = [p for p in passes if not p.endswith("=0")]
        if rs.get("ok"):
            val = ", ".join(htmllib.escape(p) for p in passes)
            if odd:
                val += (' <span title="files changed while rsync was scanning '
                        "(live system), that is normal\">&mdash; changed during scan</span>")
        else:
            val = ('<b style="color:#c33">incomplete copy: '
                   + ", ".join(htmllib.escape(p) for p in odd) + "</b>")
        rows.append(("rsync passes", val))

    rec = st.get("record_dir")
    if isinstance(rec, str) and rec.startswith("/"):
        rows.append(("Reconstruction record", "inside the mirror at "
                                              f"{htmllib.escape(rec)}"))
    return ('<div style="font-size:11px;line-height:1.5"><table class="kv">\n'
            + "".join(f"<tr><th>{k}</th><td>{v}</td></tr>\n" for k, v in rows)
            + "</table></div>")


RB_ISO = "%Y-%m-%d %H:%M:%S UTC"      # F38: the "Started ..." format for the next reboot


def next_reboot_at(st, now_utc, cfg=None, rescue=None):
    """F38: when this box will next reboot — the answer the header has to give.

    {"state", "label", "epoch", "iso"}; epoch/iso are None unless a moment is really
    scheduled, because a reboot only happens when a kernel is pending AND the policy
    is armed AND the gates are green. The header line and the policy section must not
    disagree, so both call this one function.
    """
    cfg = cfg or REBOOT
    now_epoch = int(now_utc.timestamp())
    if rescue:
        return {"state": "stop", "epoch": None, "iso": None,
                "label": "needs a human (boot storm: rescue lock in place)"}
    if not cfg.get("enable"):
        return {"state": "off", "epoch": None, "iso": None,
                "label": "not planned (policy off)"}
    if st is None:
        return {"state": "off", "epoch": None, "iso": None,
                "label": "not planned (policy off)"}
    if not st.get("pending_kernel"):
        recent = [e for e in _reboot_recent(st, now_utc, cfg) if e.get("kind") != "unexpected"]
        if recent:
            return {"state": "none", "epoch": None, "iso": None,
                    "label": f"not planned (last reboot "
                             f"{humanize_secs(now_epoch - int(recent[-1]['at_epoch']))} ago)"}
        return {"state": "none", "epoch": None, "iso": None,
                "label": "not planned (no kernel pending)"}
    if st.get("reboot_no_effect") == st.get("pending_kernel"):
        return {"state": "stop", "epoch": None, "iso": None,
                "label": "needs a human (a reboot for this kernel changed nothing)"}
    dry = " (dry-run)" if cfg.get("dry_run") else ""
    when = now_utc if reboot_window_open(now_utc, cfg) else next_window_start(now_utc, cfg)
    inside = when == now_utc
    block_now = list(st.get("blockers") or []) if inside else []
    when_epoch = int(when.replace(second=0, microsecond=0).timestamp())
    iso = when.strftime(RB_ISO)
    if inside and block_now:
        return {"state": "hold", "epoch": None, "iso": None,
                "label": f"held: {'; '.join(block_now[:3])}" + dry}
    if not inside:
        budget = reboot_budget_blockers(st, when, cfg)
        if budget:
            nxt = next_window_start(when + timedelta(minutes=1), cfg)
            return {"state": "hold", "epoch": None, "iso": None,
                    "label": f"held: {'; '.join(budget[:2])}, first open window "
                             f"{nxt.strftime(RB_ISO)}" + dry}
        iso = when.strftime("%Y-%m-%d %H:%M UTC")     # minute slot, no fake seconds
    return {"state": "soon" if inside else "planned", "epoch": when_epoch, "iso": iso,
            "label": (f"{iso} — in the window {window_label(cfg)}" if inside else iso)
                     + dry}


def render_reboot_span(nxt):
    """F38: the next-reboot answer as HTML — a date plus a live countdown span when
    a moment is scheduled, plain coloured text otherwise."""
    if nxt.get("epoch"):
        return (f'<span class="rb-{nxt["state"]}">'
                + htmllib.escape(nxt["label"])
                + ' <span id="nextrb-in"></span></span>')
    return f'<span class="rb-{nxt.get("state", "off")}">' + htmllib.escape(
        nxt.get("label") or "?") + "</span>"


def render_head_rows(started, nxt):
    """F38: the header facts block as table rows — Started/Updated (F18) and the next
    reboot in one format ("2026-12-06 03:15:00 UTC (in 3 d 5 h)") instead of loose
    text lines. Values stay in the DOM as meta tags/spans so the browser keeps them
    live between the 58 s reloads."""
    rows = []
    if started is not None:
        rows.append('<tr><th>Started</th><td><span id="started"></span></td></tr>')
    rows.append('<tr><th>Updated</th><td><span id="upd"></span></td></tr>')
    rows.append(f"<tr><th>Next reboot</th><td>{render_reboot_span(nxt)}</td></tr>")
    return "\n".join(rows)


# F45: page footer with version, deployed git hash and repo link. The hash is
# read fresh every run from GIT_REV_FILE (written by the deploy, box-local):
# after a manual engine swap on the box the footer cannot silently keep an old
# hash, and the engine file itself stays byte-identical to the repo (the hash
# is never baked into the source). Only hex hashes 7..40 chars are accepted;
# anything else renders "unknown" instead of passing junk into the page.
def read_git_rev():
    try:
        with open(GIT_REV_FILE, "r", encoding="utf-8") as f:
            rev = f.read().strip()
    except OSError:
        return None
    if re.fullmatch(r"[0-9a-f]{7,40}", rev):
        return rev[:7]
    return None


def version_footer_html():
    rev = read_git_rev() or "unknown"
    repo_name = htmllib.escape(MESHBOX_REPO_URL.split("//", 1)[1])
    return ('<footer class="ver">meshbox v{v} &middot; git <code>{g}</code> '
            '&middot; <a href="{u}">{r}</a></footer>').format(
        v=htmllib.escape(MESHBOX_VERSION), g=htmllib.escape(rev),
        u=htmllib.escape(MESHBOX_REPO_URL), r=repo_name)


HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>{title}</title>
<meta http-equiv="refresh" content="58">   <!-- auto-reload just before each cron minute -->
<meta name="updated" content="{iso}">
{started_meta}
<style>
    body {{ background:#111; color:#0f0; font-family:'Courier New',monospace; margin:0; padding:16px 20px; }}
    h2 {{ margin:0 0 4px; font-size:15px; text-align:center; font-weight:normal; }}
    .sub {{ text-align:center; font-size:12px; color:#7a7; margin-bottom:14px; }}
    table {{ width:100%; border-collapse:collapse; font-size:15px; }}
    th, td {{ padding:6px 14px; border-bottom:1px solid #233; text-align:left; }}
    thead th {{ color:#9f9; background:#152415; border-bottom:2px solid #0f0; }}
    td.num, th.num {{ text-align:right; }}
    .key {{ letter-spacing:2px; }}
    tr:hover {{ background:#182a18; }}
    .none {{ padding:16px 0; text-align:center; color:#7a7; font-size:14px; }}
    footer {{ margin-top:12px; font-size:11px; color:#575; text-align:center; }}
    h3 {{ color:#9f9; font-size:14px; font-weight:normal; margin:20px 0 6px; border-bottom:1px solid #233; padding-bottom:3px; }}
    table.sortable thead th {{ cursor:pointer; user-select:none; }}
    table.sortable thead th:hover {{ background:#1c331c; }}
    .sortarrow {{ display:inline-block; min-width:8px; margin-left:4px; color:#3d5c3d; font-size:11px; }}
    th[data-mode] .sortarrow {{ color:#7f7; }}
    .tbtn {{ background:#000; color:#7f7; border:1px solid #7f7; border-radius:3px;
             font-family:'Courier New',monospace; font-size:11px; padding:2px 8px; cursor:pointer; }}
    .tbtn:hover {{ background:#7f7; color:#000; }}
    .tresult {{ color:#575; font-size:11px; margin-left:6px; }}
    /* F50: the admin area (mTLS listener :8443) labels itself; this element is
       inserted only in the admin variant, never on the public page. */
    .area-badge {{ display:inline-block; margin:0 0 6px; padding:1px 8px;
                   border:1px solid #fd5; color:#fd5; font-size:11px;
                   text-transform:uppercase; letter-spacing:1px; }}
    /* F51: both areas say what they are and link to their sibling area. */
    .area-badge.area-public {{ border-color:#7af; color:#7af; }}
    .area-line {{ text-align:center; margin:0 0 10px; }}
    .area-link {{ color:#fd5; font-size:11px; text-decoration:underline;
                  cursor:pointer; margin-left:6px; }}
    .area-hint {{ color:#575; font-size:11px; }}
    /* F30: signal stairs (▁..█) in the live SNR cell; dim steps = not reached */
    .sig {{ display:inline-block; font-size:12px; line-height:1; letter-spacing:-1px;
            vertical-align:middle; white-space:nowrap; }}
    .sig .sig-off {{ color:#3c3c3c; }}
    /* F46: the stair gets its own column — fixed centred cell so bars of
       consecutive rows sit exactly under each other. */
    td.snr {{ text-align:center; }}
    /* F31: external map link on node names (only when the full key is known) */
    table.sortable a {{ color:inherit; text-decoration:none;
                        border-bottom:1px dotted #585; }}
    table.sortable a:hover {{ color:#cfc; border-bottom-color:#cfc; }}
    .ext {{ font-size:10px; color:#8ab88a; margin-left:2px; }}
    /* F38: header facts table — the station identity, the clocks and the next
       reboot as one grouped block in the design of the sections below it.
       F43: every kv table is left-aligned and full-width like all other tables
       on the page — one table design, no islands of centered compact layout. */
    table.kv {{ width:100%; margin:0 0 14px; border-collapse:collapse;
                font-size:13px; }}
    table.kv th, table.kv td {{ border-bottom:1px solid #233; padding:4px 12px;
                                text-align:left; }}
    table.kv thead th {{ color:#9f9; background:#152415; border-bottom:2px solid #0f0; }}
    table.kv td.num {{ text-align:right; color:#7a7; white-space:nowrap; }}
    .rb-off {{ color:#7a7; }}
    .rb-hold {{ color:#fc0; }}
    .rb-soon {{ color:#ff7; }}
    .rb-stop {{ color:#f66; }}
    /* F45: version/git footer — the line right at the page bottom, a touch
       closer to the section footer above it than that one is to its table. */
    footer.ver {{ margin-top:6px; }}
</style>
</head>
<body>
<h2>{station}</h2>
<table class="kv" id="tbl-head"><tbody>
<tr><th>MeshCore</th><td>{node}</td><td class="num">{freq}</td></tr>
<tr><th>MeshCom</th><td>{meshcom_name}</td><td class="num">{meshcom_freq}</td></tr>
{head_rows}
</tbody></table>
<h3>MeshCore Neighbors</h3>
{table}
{keymap_bar}
{meshcom_table}
{extra_sections}
<footer>every node ever heard, merged with this run&apos;s live SNR &middot; source: repeater CLI
<code>neighbors</code> over {src_port} &middot; updated every minute by cron</footer>
{version_footer}
<script>
(function () {{
    var t0 = new Date(document.querySelector('meta[name=updated]').content);
    var ms = document.querySelector('meta[name=started]');
    var t1 = ms ? new Date(ms.content) : null;   // F18: system boot time (absent if unreadable)
    var mr = document.querySelector('meta[name=next-reboot]');
    var t2 = mr ? new Date(mr.content) : null;   // F38: planned reboot (absent if not planned)
    function tick() {{
        var s = Math.max(0, Math.floor((Date.now() - t0.getTime()) / 1000));
        document.getElementById('upd').textContent =
            t0.toISOString().replace('T', ' ').slice(0, 19) + " UTC (" + human(s) + " ago)";
        if (t1 && !isNaN(t1.getTime())) {{
            var u = Math.max(0, Math.floor((Date.now() - t1.getTime()) / 1000));
            document.getElementById('started').textContent =
                t1.toISOString().replace('T', ' ').slice(0, 19) + " UTC (" + human(u) + " ago)";
        }}
        var lc = document.getElementById('local-clock');   // F24: viewer's own clock, live
        if (lc) lc.textContent = new Date().toISOString().replace('T', ' ').slice(0, 19) + " UTC";
        var nr = document.getElementById('nextrb-in');     // F38: countdown to the planned reboot
        if (nr && t2) {{
            var r = t2.getTime() - Date.now();
            nr.textContent = r <= 0 ? "now" : "(" + human(Math.floor(r / 1000)) + ")";
        }}
    }}
    function human(s) {{
        if (s < 60) return s + " s";
        if (s < 3600) return Math.floor(s / 60) + " m " + (s % 60) + " s";
        if (s < 86400) return Math.floor(s / 3600) + " h " + Math.floor((s % 3600) / 60) + " m";
        return Math.floor(s / 86400) + " d " + Math.floor((s % 86400) / 3600) + " h";
    }}
    tick(); setInterval(tick, 1000);
}})();
</script>
<script>
/*__SORTJS__*/
</script>
<script>
/*__AREAJS__*/
</script>
</body>
</html>
"""


# Client-side table sorting (injected verbatim; no .format placeholders inside).
# Every sortable header shows an indicator from the start: faint up/down cross on all
# columns (they are clickable), bright arrow on the active column with its direction.
# Tables load pre-sorted (nodes table: "Last seen" asc=freshest first; others:
# first column asc); a click cycles asc -> desc -> device order.
SORT_JS = """(function () {
    'use strict';
    document.querySelectorAll('table.sortable').forEach(function (t) {
        var ths = t.tHead.rows[0].cells;
        function activate(th, idx, next) {
            for (var j = 0; j < ths.length; j++) {
                ths[j].removeAttribute('data-mode');
                ths[j].querySelector('.sortarrow').textContent = '\\u2195';
            }
            var all = Array.prototype.slice.call(t.tBodies[0].rows);
            // F24: rows with data-pin stay on top for every sort direction.
            var pinned = all.filter(function (r) { return r.getAttribute('data-pin'); });
            var rows = all.filter(function (r) { return !r.getAttribute('data-pin'); });
            if (next) {
                th.setAttribute('data-mode', next);
                th.querySelector('.sortarrow').textContent = next === 'asc' ? '\\u25b2' : '\\u25bc';
                var dir = next === 'asc' ? 1 : -1;
                rows.sort(function (a, b) {
                    var ca = a.cells[idx], cb = b.cells[idx];
                    if (!ca || !cb) return 0;
                    var va = ca.getAttribute('data-sort');
                    var vb = cb.getAttribute('data-sort');
                    if (va === null) va = ca.textContent.trim();
                    if (vb === null) vb = cb.textContent.trim();
                    var na = parseFloat(va), nb = parseFloat(vb);
                    if (!isNaN(na) && !isNaN(nb)) return (na - nb) * dir;
                    return va < vb ? -dir : (va > vb ? dir : 0);
                });
            } else {
                rows.sort(function (a, b) {
                    return parseInt(a.getAttribute('data-order'), 10)
                         - parseInt(b.getAttribute('data-order'), 10);
                });
            }
            var tbody = t.tBodies[0];
            pinned.concat(rows).forEach(function (r) { tbody.appendChild(r); });
        }
        for (var i = 0; i < ths.length; i++) (function (th, idx) {
            var arrow = document.createElement('span');
            arrow.className = 'sortarrow';
            th.appendChild(arrow);
            th.title = 'click to sort - again to reverse, third click restores device order';
            th.onclick = function () {
                var mode = th.getAttribute('data-mode') || '';
                activate(th, idx, (mode === '') ? 'asc' : (mode === 'asc' ? 'desc' : ''));
            };
        })(ths[i], i);
        if (ths.length) {
            // Initial state: the merged nodes table opens sorted by "Last seen"
            // (column 2, age ascending = freshest first, matching the server
            // row order); every other table starts with its first column asc.
            // F32: the MeshCom table opens by "Last seen" (column 2) too —
            // F46 gave it the Node column, so the age column moved to idx 2.
            var init = (t.id === 'tbl-nodes' && ths.length > 2) ? 2
                     : (t.id === 'tbl-meshcom' && ths.length > 2) ? 2 : 0;
            activate(ths[init], init, 'asc');
        }
    });
})();"""


BAR_CHARS = "\u2581\u2582\u2583\u2584\u2585\u2586\u2587\u2588"  # ▁▂▃▄▅▆▇█


def snr_level(db):
    """F30: signal-stairs level 0..8 for an SNR dB value.

    Scale BAR_MIN..BAR_MAX (defaults -20..+8 dB = the SF12 decode floor up
    to a saturated link): BAR_MIN reaches the first step, each further step
    is a quarter of the remaining scale; BAR_MAX and above = 8 (full).
    Below BAR_MIN: 0 (stairs fully dim).
    """
    if db < BAR_MIN:
        return 0
    idx = int(7.0 * (db - BAR_MIN) / (BAR_MAX - BAR_MIN))
    return max(0, min(idx + 1, 8))


def render_name_cell(key, name_e):
    # F31: wrap an already-escaped name in a map.meshcore.io deep link when the
    # full public key is known (see node_link_url); plain text otherwise. The
    # small arrow marks the external link. data-sort stays the plain name.
    full = KEY_MAP.get(key)
    url = node_link_url(key, full) if full else ""
    if url and url.lower().startswith(("http://", "https://")):
        return (f'<td data-sort="{name_e.lower()}">'
                f'<a href="{htmllib.escape(url, quote=True)}" target="_blank" '
                f'rel="noopener" title="Show node on map.meshcore.io">'
                f'{name_e}<span class="ext">\u2197</span></a></td>')
    return f'<td data-sort="{name_e.lower()}">{name_e}</td>'


def load_keymap_status():
    # F31: last key-lookup outcome for the label below the table; None if none.
    try:
        with open(KEYMAP_STATUS_FILE, "r", encoding="utf-8") as f:
            st = json.load(f)
        if isinstance(st, dict):
            return st
    except (OSError, ValueError):
        pass
    return None


# F31: button + status label under the nodes table. The helper (mesh-keymap.py)
# fetches the public map list (~19 MB gzipped — the confirm text warns about
# exactly that); the service route enforces single-flight + cooldown. Result
# of the LAST run (button or manual CLI) is read from keymap-status.json.
KEYMAP_JS = """
<script>
(function () {
    var btn = document.getElementById('keymap-btn');
    if (!btn) return;
    btn.onclick = function () {
        var msg = document.getElementById('keymap-msg');
        if (!confirm('Update node lookup data?\\n\\n'
                     + 'This downloads the FULL public node list from\\n'
                     + 'map.meshcore.io (~19 MB compressed, one request)\\n'
                     + 'to refresh the external map links.')) return;
        msg.textContent = 'started \\u2026';
        btn.disabled = true;
        fetch('/keymap-update', {method: 'POST', body: ''})
          .then(function (r) {
              return r.json()
                     .then(function (d) { return [r.status, d]; },
                           function () { return [0, {}]; });
          })
          .then(function (rd) {
              var d = rd[1];
              if (d.ok) msg.textContent = 'running \\u2014 label updates on the next page reload';
              else if (d.skipped) msg.textContent = 'skipped: ' + (d.reason || 'cooldown');
              else msg.textContent = 'error: ' + (d.error || 'unknown (HTTP ' + rd[0] + ')');
              btn.disabled = false;
          })
          .catch(function (e) { msg.textContent = 'error: ' + e; btn.disabled = false; });
    };
})();
</script>"""


def keymap_bar_html():
    km = load_keymap_status()
    if km:
        res = str(km.get("result", ""))
        color = {"OK": "#7f7", "FAIL": "#f95"}.get(res, "#9a9")
        txt = ('Last node lookup: ' + htmllib.escape(str(km.get("last_run", "?")))
               + ' &mdash; <span style="color:' + color + '">'
               + htmllib.escape(res) + '</span>')
        if km.get("detail"):
            txt += (' <span style="color:#9a9">('
                    + htmllib.escape(str(km["detail"])) + ')</span>')
    else:
        txt = '<span style="color:#575">no node lookup data yet</span>'
    # F50: the updater POSTs to a root helper on the box, so button, its result
    # span and its JS are admin-area only. The status text (when the map was last
    # fetched) is read-only information and stays public.
    return ('<div class="sub" style="margin:6px 0 2px">' + txt
            + admin_only(' <button type="button" class="tbtn" id="keymap-btn"'
                         ' title="Fetch the public map.meshcore.io node list (~19 MB)'
                         ' and refresh the node key map">'
                         '&#8635; Update node lookup data</button>'
                         ' <span class="tresult" id="keymap-msg"></span>'
                         '/*__KEYMAPJS__*/')
            + "</div>\n")


# F46: the SNR stair and its dB number live in separate cells — with one cell
# per row the bars stand exactly under each other (before, the variable-width
# "+12.34" text next to the stair shifted bars horizontally). Value semantics
# changed with the same stroke: the column shows the SNR of each node's most
# recent sighting (state "snr_db", filled by both update functions), so every
# row carries a value and not just this run's list. Rows heard in this very
# run render in full signal colour, older values dim one step — the user sees
# what is live and what is history. The title names the minute.
def snr_color(db):
    return "#7f7" if db >= -6 else ("#fd5" if db >= -18 else "#f95")


def snr_bar_cell_html(db, live):
    if db is None:
        return '<td class="snr"></td>'
    color = snr_color(db) if live else "#5b8b5b"
    lvl = snr_level(db)                          # F30: signal stairs
    return ('<td class="snr" style="color:' + color + '">'
            '<span class="sig">'
            + (f'<span style="color:{color}">{BAR_CHARS[:lvl]}</span>' if lvl else "")
            + f'<span class="sig-off">{BAR_CHARS[lvl:]}</span></span></td>')


def snr_db_cell_html(db, live):
    if db is None:
        return '<td class="num">-</td>'
    color = snr_color(db) if live else "#5b8b5b"
    return (f'<td class="num" style="color:{color}" data-sort="{db:.2f}">'
            f'{db:+.2f}</td>')


# F46: one column layout shared by both neighbor tables — same percentage
# widths on two independent 100% tables is the only way to line their columns
# up vertically. MeshCom gained the empty "Node" column to take part.
COLGROUP_HTML = ('<colgroup>'
                 '<col style="width:14%">'      # Key prefix / Station
                 '<col style="width:26%">'      # Node
                 '<col style="width:12%">'      # Last seen
                 '<col style="width:12%">'      # SNR bar
                 '<col style="width:10%">'      # Last SNR (dB)
                 '<col style="width:10%">'      # Best SNR (dB)
                 '<col style="width:10%">'      # Worst SNR (dB)
                 '<col style="width:6%">'       # Sightings
                 '</colgroup>')


def build_meshcom_table(state, fresh_db, now_utc):
    """F32: sortable all-stations-ever table for the MeshCom (433) side.

    Same shape as the MeshCore table: station callsign (GW badge when the
    device saw it answering as gateway), last seen, "Last SNR" (F46: this
    run's --mheard value when live, else the SNR of the station's most recent
    hearing from state "snr_db"; stairs and dB value in separate columns),
    historical best/worst, sightings. Newest first — and unlike the device's
    own list (12 h window) our state keeps every station ever heard.
    """
    items = []
    for key, e in (state or {}).items():
        try:
            last_ts = datetime.strptime(e["last"], "%Y-%m-%d %H:%M:%S UTC").replace(
                tzinfo=timezone.utc)
        except (KeyError, ValueError):
            continue
        items.append((key, e, last_ts))
    items.sort(key=lambda t: (t[2], t[0]), reverse=True)
    if not items:
        return '<div class="none">no MeshCom stations recorded yet (-none-)</div>'
    trs = []
    for i, (key, e, last_ts) in enumerate(items):
        age = max(0, int(now_utc.timestamp() - last_ts.timestamp()))
        seen_iso = last_ts.strftime("%Y-%m-%d %H:%M:%S UTC")
        best = float(e.get("best_db", 0.0))
        worst = float(e.get("worst_db", 0.0))
        sights = int(e.get("sightings", 0))
        badge = '<span class="ext">GW</span>' if e.get("gw") == "Y" else ""
        db = (fresh_db or {}).get(key)
        live = db is not None
        if db is None:
            db = e.get("snr_db")
            try:
                db = float(db)
            except (TypeError, ValueError):
                db = None                    # old state entry, never re-heard yet
        trs.append(
            f'<tr data-order="{i}">'
            f'<td data-sort="{key.lower()}">{htmllib.escape(key)}{badge}</td>'
            '<td></td>'                          # F46: shared layout, no name here
            f'<td class="num" title="{seen_iso}" data-sort="{age}">{humanize_secs(age)}</td>'
            + snr_bar_cell_html(db, live)
            + ((f'<td class="num" style="color:{snr_color(db)}" title="heard this run" '
                f'data-sort="{db:.2f}">{db:+.2f}</td>') if live and db is not None else
               (f'<td class="num" style="color:#5b8b5b" title="{seen_iso}" '
                f'data-sort="{db:.2f}">{db:+.2f}</td>' if db is not None
                else '<td class="num">-</td>'))
            + f'<td class="num" style="color:#7f7" data-sort="{best:.2f}">{best:+.2f}</td>'
            + f'<td class="num" style="color:#f95" data-sort="{worst:.2f}">{worst:+.2f}</td>'
            f'<td class="num" data-sort="{sights}">{sights}</td></tr>')
    return ('<table class="sortable" id="tbl-meshcom">' + COLGROUP_HTML + '<thead><tr>'
            '<th>Station</th><th>Node</th>'
            '<th class="num">Last seen</th><th class="num">SNR</th>'
            '<th class="num">Last SNR (dB)</th>'
            '<th class="num">Best SNR (dB)</th><th class="num">Worst SNR (dB)</th>'
            f'<th class="num">Sightings</th></tr></thead><tbody>{"".join(trs)}</tbody></table>')


def build_merged_table(rows, state, now_utc):
    """One sortable table for every node ever heard; each row shows the SNR of its most recent sighting.

    The nodes-ever state (kept fresh by update_nodes_ever before this is called)
    supplies last-seen / best / worst / sightings and the F46 "snr_db" (value of
    the newest sighting); a row heard again in this run shows its fresh age and
    the live value in full colour, older values render dimmed. A state entry
    written before F46 has no "snr_db" yet — its row shows "-" until the next
    sighting. Newest first.
    """
    fresh_db = {key: round(snr / 4, 2) for key, _age, snr in rows}
    items = []
    for key, e in (state or {}).items():
        try:
            last_ts = datetime.strptime(e["last"], "%Y-%m-%d %H:%M:%S UTC").replace(
                tzinfo=timezone.utc)
        except (KeyError, ValueError):
            continue                              # malformed state entry -> skip row
        items.append((key, e, last_ts))
    items.sort(key=lambda t: (t[2], t[0]), reverse=True)
    if not items:
        return '<div class="none">no nodes recorded yet (-none-)</div>'
    trs = []
    for i, (key, e, last_ts) in enumerate(items):
        name_e = htmllib.escape(names.get(key, "-"))
        name_cell = render_name_cell(key, name_e)
        age = max(0, int(now_utc.timestamp() - last_ts.timestamp()))
        seen_iso = last_ts.strftime("%Y-%m-%d %H:%M:%S UTC")
        best = float(e.get("best_db", 0.0))
        worst = float(e.get("worst_db", 0.0))
        sights = int(e.get("sightings", 0))
        db = fresh_db.get(key)
        live = db is not None
        if db is None:
            db = e.get("snr_db")
            try:
                db = float(db)
            except (TypeError, ValueError):
                db = None                    # pre-F46 state entry, not re-heard yet
        db_cell = ((f'<td class="num" style="color:{snr_color(db)}" title="heard this run" '
                    f'data-sort="{db:.2f}">{db:+.2f}</td>') if live and db is not None else
                   (f'<td class="num" style="color:#5b8b5b" title="{seen_iso}" '
                    f'data-sort="{db:.2f}">{db:+.2f}</td>' if db is not None
                    else '<td class="num">-</td>'))
        trs.append(
            f'<tr data-order="{i}">'
            f'<td class="key" data-sort="{key}">{key}</td>'
            f'{name_cell}'
            f'<td class="num" title="{seen_iso}" data-sort="{age}">{humanize_secs(age)}</td>'
            + snr_bar_cell_html(db, live)
            + db_cell
            + f'<td class="num" style="color:#7f7" data-sort="{best:.2f}">{best:+.2f}</td>'
            f'<td class="num" style="color:#f95" data-sort="{worst:.2f}">{worst:+.2f}</td>'
            f'<td class="num" data-sort="{sights}">{sights}</td></tr>')
    return ('<table class="sortable" id="tbl-nodes">' + COLGROUP_HTML + '<thead><tr>'
            '<th>Key prefix</th><th>Node</th>'
            '<th class="num">Last seen</th><th class="num">SNR</th>'
            '<th class="num">Last SNR (dB)</th>'
            '<th class="num">Best SNR (dB)</th><th class="num">Worst SNR (dB)</th>'
            f'<th class="num">Sightings</th></tr></thead><tbody>{"".join(trs)}</tbody></table>')


def write_html(rows, now_utc, nodes_ever=None, usb_infos=None, src_port="-", ntp=None,
               ups=None, wd_devices=None, storages=None, temps=None, temps_ever=None,
               nets=None, net_heal=None, meshcom_ever=None, meshcom_fresh=None,
               reboot_st=None, boot_st=None, apt_st=None, apt_manual=None,
               os_facts=None, apt_cnt=None, mirror_st=None,
               wlan_scan=None, wifi_iface=None):
    if nodes_ever is not None:
        table = build_merged_table(rows, nodes_ever, now_utc)
    else:
        table = '<div class="none">no neighbors yet (-none-)</div>'
    # F32: MeshCom side table right below the MeshCore one (user: both networks
    # worth watching; order is ours to pick). meshcom_ever None = no MeshCom
    # port probed at all (then the section would be noise) — show only when we
    # actually talk to a MeshCom device.
    meshcom_html = ""
    if meshcom_ever is not None:
        meshcom_html = ("<h3>MeshCom Neighbors</h3>\n"
                        + build_meshcom_table(meshcom_ever, meshcom_fresh, now_utc))

    sections = []
    if usb_infos is not None:
        sections.append("<h3>USB serial devices</h3>\n" + render_usb_html(usb_infos))
    # F12: presence watchdog right after the serial table - same hardware, different question.
    if wd_devices is not None:
        sections.append("<h3>USB device watchdog</h3>\n"
                        + render_usb_watchdog_html(wd_devices, now_utc))
    # F42: "what is this machine, and what is pending on it" — the OS facts and the
    # F41 package-source block form one question chain and sit above the network
    # block by user spec (2026-12-05): package source moved up from under the
    # policy blocks, directly below the OS block it explains.
    if os_facts is not None:
        sections.append("<h3>Operating system</h3>\n"
                        + render_os_html(os_facts, apt_cnt, apt_st, now_utc))
    # F41: rendered whenever a record or a broken record exists, so "the selector
    # never ran" is visible too (the 2026-12-02 lesson: a mechanism nobody can
    # see is a mechanism nobody trusts).
    if apt_st is not None:
        sections.append("<h3>Package source</h3>\n"
                        + render_apt_source_html(apt_st, now_utc, manual=apt_manual))
    # F26: how to reach the box — after the machine/package blocks (user spec
    # 2026-11-21, order refined by F42 user spec 2026-12-05).
    if nets is not None:
        sections.append("<h3>Network interfaces</h3>\n" + render_network_html(nets)
                        + render_net_heal_html(net_heal, now_utc)
                        + render_wlan_scan_html(wlan_scan or {}, now_utc, wifi_iface))
    # F49: the radio chips are the second half of "how do I reach this station" —
    # own table (own source: the chips' serial console), own section right next
    # to the Pi's interfaces (plan order: Network interfaces · Radio devices).
    if usb_infos is not None:
        sections.append("<h3>Radio devices (ESP32)</h3>\n"
                        + render_radio_devices_html(usb_infos))
    # F37: the reboot policy belongs right under the network/self-heal block - both
    # answer "what does this box do on its own, and when did it last do it".
    if reboot_st is not None or boot_st is not None:
        sections.append("<h3>Reboot policy</h3>\n"
                        + render_reboot_html(reboot_st, now_utc, boot_st=boot_st))
    # F39: the box's own boot history directly below it — with F37 off this is the
    # only place that answers "how often did this box boot, and how long did each
    # boot live" (the 2026-12-02 storm was invisible without it).
    if boot_st is not None:
        sections.append("<h3>Boot guard</h3>\n" + render_boot_guard_html(boot_st))
    # F19: physical storage (sd*) with size/usage/mounts — between watchdog and clock.
    if storages is not None:
        sections.append("<h3>Storage</h3>\n" + render_storage_html(storages))
    # F47: the backup mirror answers the question the media table leaves open — is one
    # of these disks a proven bootable copy, and when was it last made? Directly under
    # Storage, and shown whenever a manifest exists or the mirror script is installed.
    if mirror_st is not None:
        sections.append("<h3>Backup mirror</h3>\n" + render_mirror_html(mirror_st, now_utc))
    # F13: always shown — the Pi system row and the manual time-sync buttons must be
    # visible even when no device clock is present (that is often exactly when NTP is down).
    if ntp is not None:
        sections.append("<h3>Clock &amp; NTP</h3>\n"
                        + render_clock_section(usb_infos, ntp, now_utc))
    # F25: Temperatures table — positioned by user spec (2026-11-06): after the
    # clock, before the power section.
    if temps is not None:
        sections.append("<h3>Temperatures</h3>\n"
                        + render_temps_html(temps, temps_ever))
    # F14: readings last — user's choice (2026-10-11): the PiUPS+ / Power section moved from
    # first among the extras to the end of the page.
    if ups is not None:
        sections.append("<h3>PiUPS+ / Power</h3>\n" + render_piups_section(ups))
    extra = "\n".join(sections)

    # F18: "Started" uptime line — system boot time from /proc/uptime (wall-clock
    # derived; see boot_time_utc). Omitted entirely when unreadable, so a wrong
    # timestamp never shows. F38: these lines became rows of the header facts table,
    # joined by the next reboot (the question the old layout never answered).
    started = boot_time_utc(now_utc)
    nxt = next_reboot_at(reboot_st, now_utc, REBOOT, (boot_st or {}).get("rescue"))
    head_rows = render_head_rows(started, nxt)
    started_meta = ""
    if started is not None:
        started_meta = f'<meta name="started" content="{started.isoformat(timespec="seconds")}">'
    if nxt.get("epoch"):
        started_meta += ('\n<meta name="next-reboot" content="'
                         + datetime.fromtimestamp(nxt["epoch"], timezone.utc).isoformat(
                             timespec="seconds") + '">')

    page = HTML_TEMPLATE.format(
        iso=now_utc.isoformat(timespec="seconds"),
        title=PAGE_TITLE, station=STATION,
        started_meta=started_meta, head_rows=head_rows,
        node=NODE_NAME, freq=MESHCORE_FREQ,
        meshcom_name=htmllib.escape(MESHCOM_NAME), meshcom_freq=MESHCOM_FREQ,
        table=table, keymap_bar=keymap_bar_html(),
        meshcom_table=meshcom_html,
        extra_sections=extra, src_port=src_port,
        version_footer=version_footer_html())
    page = page.replace("/*__SORTJS__*/", SORT_JS)
    page = page.replace("/*__KEYMAPJS__*/", KEYMAP_JS)
    page = page.replace("/*__AREAJS__*/", AREA_JS)
    # F50: split into the two areas. The JS placeholders are substituted BEFORE
    # the split, so the admin-only JS sits inside the marked regions and leaves
    # the public page together with its button — the public page never mentions
    # a write endpoint (checked by test-f50).
    public_page, admin_page = split_admin_areas(page)
    if PAGE_MODE == "admin":
        targets = [(HTML_OUT, admin_page)]
    elif PAGE_MODE == "public":
        targets = [(HTML_OUT, public_page)]
    else:
        targets = [(HTML_OUT, public_page), (admin_out_path(), admin_page)]
    for path, body in targets:
        publish_page(path, body)


def publish_page(path, page):
    """F22: atomic publish — write a sibling .tmp then os.replace() so a browser
    refreshing mid-write never sees a half-written page (same pattern as the
    state files). Keep the mode of the existing target (installed 666 so the
    engine user can replace it and nginx can still read it). F50: used for both
    page areas."""
    tmp = path + ".tmp"
    try:
        mode = os.stat(path).st_mode & 0o777
    except OSError:
        mode = 0o644
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(page)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def main():
    global names
    # Per-port flocks (inside probe_port) keep us from fighting interactive
    # meshcli / esptool sessions on a single port; the other port still runs.

    names = load_names()
    import serial as pyserial            # from meshcore-venv

    ports = sorted(glob.glob(PORTS_GLOB))
    if not ports:
        log(f"ERROR: no {PORTS_GLOB} devices present")
        return 1

    now_utc = datetime.now(timezone.utc)
    # F24: pick up (and consume) a queued manual time-sync request from the
    # dashboard service before probing, so the matching port probe applies it
    # under the normal per-port flock and verifies it in the same run.
    manual = load_manual_sync_request()
    # F49: consume a queued WLAN-scan request (the /wlan-scan button left it via
    # the loopback service) and take the snapshot NOW, in this run — only if this
    # box really has a working WLAN interface; nothing here ever brings one up.
    wifi_iface = find_wifi_iface()
    if consume_wlan_scan_request():
        if wifi_iface:
            run_wlan_scan(wifi_iface, now_utc=now_utc)
        else:
            log("wlan-scan request: no working WLAN interface at this box — dropped")
    wlan_scan = load_wlan_scan()
    infos = [probe_port(p, pyserial, now_utc, manual=manual) for p in ports]
    ensure_state_dir()

    # F32: fold this run's MeshCom --mheard rows into the all-stations-ever
    # state; fresh_db feeds the live-SNR column of the MeshCom table.
    mh_rows = [r for info in infos for r in info.get("mh_rows", [])]
    if any(info.get("role") == "meshcom" for info in infos):
        meshcom_ever = update_meshcom_ever(mh_rows, now_utc)
    else:
        meshcom_ever = None
    meshcom_fresh = {str(r.get("call", "")).upper(): r.get("snr_db")
                     for r in mh_rows if r.get("call")}

    # F7: merge live classification with the persisted mapping (ports.json).
    # Unresponsive ports fall back to their saved role and get flagged stale;
    # a differing live role is logged as a USB-swap event. Core selection below
    # therefore also sees roles restored from state, so a hung console on the
    # repeater port degrades gracefully (stale flag + empty table) instead of
    # "no MeshCore port identified".
    apply_port_persistence(infos, now_utc)
    ntp = system_ntp_status()
    ups = read_piups(now_utc)
    # F12: USB presence watchdog (bridges + sticks); state survives reboots.
    wd_devices = usb_watchdog(now_utc)
    # F19: physical storage overview (sd* disks, df-style usage per disk).
    storages = storage_info()
    # F25: temperature readings + permanent absolute min/max history (survives
    # reboots like the other state files; delete temps-ever.json to reset).
    temps = read_temps()
    temps_ever = update_temps_ever(temps, now_utc)
    # F26: live network interface snapshot (iproute2 JSON; no state file).
    nets = network_info()
    # F39: the boot guard runs first and whether or not F37 is armed: it records
    # this boot (boot-history.json, fsynced) and knows if the box is in a boot
    # storm. Everything below that can reboot honours its rescue lock.
    boot_st = boot_guard(now_utc)
    rescue_now = (boot_st or {}).get("rescue")   # None: no storm, or guard off
    # F36: the same snapshot drives a watchdog - a tracked interface that stays
    # IPv4-less gets repaired, not just displayed (net-heal.json keeps the record).
    # F37: a fourth ladder rung asks for a reboot; the request is collected here and
    # executed at the very end of this run, after page and state files are written,
    # so the box always documents why it went down. The rc stored in the ladder
    # attempt is then the rc of the request (0 = requested), not of the command.
    reboot_requests = []

    def request_reboot(reason, dry_run=None, kind="policy", rescue=None):
        reboot_requests.append({"reason": reason, "dry_run": dry_run, "kind": kind,
                                "rescue": rescue})
        return 0

    net_heal = net_self_heal(nets, now_utc, rebooter=request_reboot,
                             rescue=rescue_now)
    # F37: reboot policy - pending kernels, the maintenance window, the health gates
    # and the boot bookkeeping (reboot.json keeps the record).
    reboot_st = reboot_policy(nets, ups, temps, now_utc, net_heal=net_heal,
                              rebooter=request_reboot, rescue=rescue_now,
                              boot_st=boot_st)
    # F41: read-only view of what the window's selector last picked (apt-proxy.json).
    # The engine never probes a proxy: that would put radio time into every cron minute.
    apt_st = load_apt_proxy_state()
    # F48: the sidecar of the last button press (meshbox-apt-probe.py wrote it).
    # One file read under /run; the engine itself still never probes anything.
    apt_manual = load_apt_manual_probe()
    # F42: OS facts (all local reads) plus the cached upgradable count — apt list
    # reads only the local index and runs at most once per OS_APT_COUNT_TTL_S.
    os_facts = load_os_facts()
    # F47: the F44 mirror's manifest (source side, already written by the mirror
    # script). One JSON read — no mount, no subprocess, nothing that costs radio time.
    mirror_st = load_mirror_manifest()
    apt_cnt = apt_upgradable_state(now_utc)

    cores = [p for p in infos if p["role"] == "meshcore"]
    if len(cores) > 1:
        log(f"warning: {len(cores)} ports answered as MeshCore: "
            f"{[c['port'] for c in cores]} (using the first)")
    core = cores[0] if cores else None

    entries = list(core["rows"]) if core is not None else []
    src_port = core["port"] if core is not None else "-"
    if core is None:
        log("ERROR: no MeshCore port identified this run (see USB table on the page)")

    # Deduplicate: keep the newest observation (lowest secs_ago) per node.
    best = {}
    for key, age, snr in entries:
        if key not in best or age < best[key][0]:
            best[key] = (age, snr)
    rows = sorted(((k, a, s) for k, (a, s) in best.items()), key=lambda r: r[1])

    nodes_ever = update_nodes_ever(rows, now_utc)
    write_html(rows, now_utc, nodes_ever, usb_infos=infos, src_port=src_port, ntp=ntp,
               ups=ups, wd_devices=wd_devices, storages=storages,
               temps=temps, temps_ever=temps_ever, nets=nets, net_heal=net_heal,
               meshcom_ever=meshcom_ever, meshcom_fresh=meshcom_fresh,
               reboot_st=reboot_st, boot_st=boot_st, apt_st=apt_st,
               apt_manual=apt_manual,
               os_facts=os_facts, apt_cnt=apt_cnt, mirror_st=mirror_st,
               wlan_scan=wlan_scan, wifi_iface=wifi_iface)
    def _role_tag(p):
        return p["role"] + ("(stale)" if p.get("stale") else "")
    roles = ", ".join(f"{os.path.basename(p['port'])}={_role_tag(p)}" for p in infos)
    if ups is not None:
        ubat, icas = ups["volts"].get("U_Bat"), ups["volts"].get("I_Rasp")
        piups_tag = f"piups {ups['stale_s']} s old"
        if ubat is not None and icas is not None:
            piups_tag += f" U_Bat={ubat} mV I_Rasp={icas} mA"
    else:
        piups_tag = "piups no data (log missing or below LogLevel=debug)"
    wd_offline = [str(d.get("label", "?")) for d in wd_devices.values()
                  if d.get("status") == "OFFLINE"]
    wd_tag = f"usb-wd {len(wd_devices) - len(wd_offline)}/{len(wd_devices)} online"
    if wd_offline:
        wd_tag += " (offline: " + ", ".join(sorted(set(wd_offline))) + ")"
    temps_tag = ("temps " + " ".join(f"{t['source']}={t['c']}C" for t in temps)
                 if temps else "temps none")
    if (nets or {}).get("ifaces"):
        net_tag = "net " + " ".join(
            f"{d['iface']}={'UP' if d['state'] == 'UP' else 'DOWN'}"
            + (f"/{d['v4'][0]['addr']}" if d["v4"] else "") for d in nets["ifaces"])
    else:
        net_tag = "net none (iproute2 unreadable)"
    # F36: only shows up when something is down or was repaired recently.
    heal_tag = net_heal_tag(net_heal, now_utc)
    # F37: shows the pending kernel / the window / the last boot - quiet when the box
    # is up to date and nothing happened recently.
    reboot_tag_txt = reboot_tag(reboot_st, now_utc, rescue=rescue_now)
    # F41: quiet while the package source works; loud when the window found nobody or
    # when the index has been aging for longer than the signatures will tolerate.
    apt_tag_txt = apt_source_tag(apt_st, now_utc)
    # F48: every button press shows up in the cron log exactly once (audit trail).
    apt_probe_txt = apt_manual_probe_tag(apt_manual)
    # F49: radio-chip WLAN flaps land in the log exactly on state change.
    wlan_txt = wlan_dev_tag(infos)
    log(f"ok: {roles}; {len(entries)} raw entries -> {len(rows)} unique node(s); "
        f"{len(nodes_ever)} node(s) in all-nodes-ever state; wrote {HTML_OUT}; "
        + (f"{len(meshcom_ever)} meshcom station(s) ever; "
           if meshcom_ever is not None else "")
        + f"{piups_tag}; {wd_tag}; {temps_tag}; {net_tag}"
        + (f"; {heal_tag}" if heal_tag else "")
        + (f"; {reboot_tag_txt}" if reboot_tag_txt else "")
        + (f"; {apt_tag_txt}" if apt_tag_txt else "")
        + (f"; {apt_probe_txt}" if apt_probe_txt else "")
        + (f"; {wlan_txt}" if wlan_txt else "")
        # F50: the second page area is named at the very END of this line so the
        # classic "wrote <public page>; …" part keeps its exact shape (test-f23
        # pins that substring) while an operator still sees both files.
        + (f"; admin page {admin_out_path()}" if PAGE_MODE == "both" else ""))
    # F37: now - and only now - the requested reboot actually goes out, after the
    # page, the state files and this log line are on disk. Everything after this
    # line races with the shutdown, so nothing else may follow.
    if reboot_requests:
        req = reboot_requests[-1]
        log(f"reboot: running the {req['kind']} request now")
        reboot_execute(req["reason"], dry_run=req["dry_run"], kind=req["kind"],
                       rescue=req.get("rescue", rescue_now))
    return 0 if core is not None else 1


if __name__ == "__main__":
    sys.exit(main())
