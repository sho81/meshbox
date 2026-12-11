# Feature history (F1–F54)

*(F52 reserved: which fields the public page may show. F53 planned: OS upgrade of the
second box, the post-quantum prerequisite.)*

F-numbers are stable internal change IDs (F40 was never used). They appear in engine comments
(e.g. "F16 moves the live log to tmpfs") and in test file names
(`test-f18.py`, `test-f19.py`, `test-f21.py` — each suite regression-covers
its feature plus the earlier ones). The pre-F18 base is covered by
`test-core.py` (F1/F4/F7/F8/F11/F12) and `test-services.py` (F13/F16);
F2/F5/F14/F15/F17 have no suite of their own (config/process or behaviors
already implied by the render checks). Dates are deploy dates on the DK0MAV
mc²-Peine-Node box.

## F1–F2 · Baseline engine — before 2026-10-10

First `mesh-neighbors.py`: probe the MeshCore repeater over its serial
console every minute and publish the neighbor page. Pre-dates this feature
log; the engine backup chain starts at `.bak-20261010-f2`.

## F3 · Sortable neighbor table — 2026-10-10

Key-prefix column first, node name second; sortable table headers, third
click restores device order.

## F4 · All-nodes-ever history — 2026-10-10

State file `/var/lib/meshcore/nodes-ever.json`: first/last seen, sightings,
best/worst SNR per node. Grows every run, survives reboots.

## F5 · Mirror discipline (process, no engine change) — 2026-10-10

Deployed files are mirrored to an operator workspace (this repo is the
published, scrubbed copy); the box stays authoritative. Kept in the list so
the F-sequence stays complete.

## F6 · USB port table from OS + serial — 2026-10-10

Every `/dev/ttyUSB*` probed and classified (MeshCore repeater vs. MeshCom)
using OS enumeration plus one serial command per port, shown with a role
column.

## F7 · Port-swap robustness — 2026-10-10

Persisted port→role mapping (`ports.json`): an unresponsive port falls back
to its saved role and is flagged stale, so a USB cable/adapter swap never
breaks the page.

## F8 · Clock auto-sync + NTP status — 2026-10-10

The repeater's clock is corrected over serial when it lags the Pi by more
than `CLOCK_SYNC_LAG_S` (120 s); an NTP status row reports the Pi's own sync
state.

## F9 · Merged nodes table + layout — 2026-10-10

One merged table — every node ever heard enriched with the live run: key
prefix, name, last seen (d/h/m), live SNR, best/worst SNR, sightings; the
separate "all nodes ever heard" table was dropped. Clock & NTP lists both
ports. Landing page widened, ASCII banner on one line.

## F10 · Pre-sorted tables, HTML-only output — 2026-10-10

All tables load pre-sorted with visible sort indicators (faint ↕ inactive,
bright ▲/▼ active). The old `meshcore.txt` companion output was removed —
the HTML page is the only published output.

## F11 · PiUPS+ / Power section — 2026-10-10

UPS status line (primary/secondary power, battery state + raw bits, button)
and a sortable table of the five traced readings (`U_Bat`, `I_Rasp`,
`U_USB`, `U_USV`, `U_Ext`) with unit conversion and per-field last-update
times. Parsed by tailing the piupsmonitor daemon's debug log — zero extra
I²C traffic. Red "daemon down?" marker when the data is older than 90 s
(`PIUPS_STALE_S`).

## F12 · USB device watchdog — 2026-10-11

ONLINE/OFFLINE state machine for every tracked peripheral (serial bridges,
storage sticks): status, humanized status age, last confirmed. Identity key
is `vendor:product[:serial]:port path`; pure `/sys` enumeration, state
survives reboots (`usb-state.json`). Catches a stick that silently vanished.
(2026-11-28 fix: a device that stays OFFLINE keeps its original transition
stamp, so the status-age column shows the true offline duration.)

## F13 · Clock & NTP everywhere + emergency time sync — 2026-10-11

Section always rendered; the Pi's system clock is the first row and the
reference for all deltas. A "set system time from your device" button POSTs
the visitor's browser clock to `/settime`, which nginx proxies to a loopback
service (`mesh-time-sync.py`, ch. in README) that sets `CLOCK_REALTIME` —
an emergency path for cold boots without NTP. Unauthenticated by design:
keep it on a trusted segment. (Superseded by F24: the button became a
per-row "set from your device", now covering the serial devices too.)

## F14 · Section order — 2026-10-11

The power section moved to the last section of the page (neighbors →
USB serial devices → watchdog → Clock & NTP → PiUPS+ / Power).

## F15 · UPS debug log off the SD card — 2026-10-11

The daemon's full debug log (~1 GB/day of writes) moved to a dedicated
ext4 USB stick mounted by UUID, so flash wear hits a cheap disposable stick
instead of the boot card.

## F16 · Log write traffic cut ≈98 % — 2026-10-11

The live debug log now lives on tmpfs (`/run/piupsmonitor/live.log`); a
small relay service (`piups-log-relay.py`) appends a verbatim, compact
subset (status changes + a reading snapshot every 5 s, plus excursions) to
the stick — ~100–150 B/s instead of ~13.5 KB/s. The engine reads the RAM
log, so page values are ≤ ~1 s old and the stick file is the forensic copy.

## F17 · Full date in power update cells — 2026-10-26

Per-field "Last update (UTC)" cells render `YYYY-MM-DD HH:MM:SS` instead of
time-only; sorting (by epoch) and tooltips unchanged.

## F18 · "Started" uptime line — 2026-10-26

Above "Updated": `Started <boot time UTC> (<uptime> ago)`, boot time derived
from `/proc/uptime` (fallback `/proc/stat btime`), omitted rather than wrong
when unreadable. The JS humanizer gained a days tier (`14 d 2 h`).
Regression suite: `test-f18.py` (19 checks, incl. current section order).

## F19 · Storage section — 2026-10-26

Every persistent physical storage disk — USB/SCSI sticks (`sd*`), the boot
SD card (`mmcblk*`), `hd*`/NVMe if present; virtual devices (`zram`, `loop`)
excluded. Columns: device, total size (sysfs), used, available, %, mount
points; usage uses df semantics summed over all partitions of a disk
(handles both `sdb1` and `mmcblk0p1` naming). The watchdog's Details column
was slimmed to the bare block name so watchdog rows map 1:1 onto storage
rows. Section sits between the watchdog and Clock & NTP. Regression suite:
`test-f19.py` (40 checks, synthetic `/sys` tree).

## F20 · CONFIG block — 2026-10-31 (refactor, no behavior change)

All operator-tunable constants gathered into one clearly marked CONFIG block
right after the imports: station identity, serial probe, output paths,
state dir (renamed `NODES_EVER_DIR` → `STATE_DIR`), clock-sync threshold,
power-log tunables (new `PIUPS_STALE_S` replaces a magic 90).

## F21 · Station identity line — 2026-10-31

Config constants `MESHCORE_FREQ`, `MESHCOM_NAME`, `MESHCOM_FREQ`; the
generated page's header now shows the full station identity (MeshCore
repeater name + 869.618 MHz, MeshCom unit name + 433.175 MHz), and a
"MeshCore Neighbors" section heading precedes the table like all other
sections. Regression suite: `test-f21.py` (9 checks).

## F22 · Atomic page publish — 2026-11-02

`neighbors.html` is no longer written in place: the engine writes a sibling
`neighbors.html.tmp` and `os.replace()`s it into position (same pattern as
the state files), so a browser refreshing mid-write can never catch a
half-written page. The tmp file inherits the target's mode. This needs
directory write access, so on the box `/var/www/html` is group-writable
(`root:www-data 2775`, setgid) and the engine user is in `www-data`.
Regression suite: `test-f22.py` (5 checks).

## F23 · Log sanitizing — 2026-11-02

The engine's `log()` passes every message through `_sanitize()`: only
printable ASCII reaches the cron log (control chars, NUL and DEL become
`?`; embedded newlines cannot forge extra log lines). This keeps
grep/less/operational queries working on the whole log file — two
historical NUL holes (reboot artifacts, not serial data) had made the
7.8 MB log "binary" for grep; they were scrubbed once at deploy time.
The log now also rotates monthly (`deploy/logrotate-d-mesh-neighbors`:
rotate 6, compress, copytruncate). Regression suite: `test-f23.py`
(5 checks).

## F24 · Manual per-row time sync — 2026-11-06

The F13 "emergency time sync" became **manual time sync**, and the single
button under the Clock & NTP table was cloned into every row. The table grew
a dedicated fifth column "Manual sync" (buttons aligned in one vertical
line; the local-time row shows `—` there). Its flat black/green
"set from your device" buttons (`.tbtn`) send the browser's epoch plus that
row's target to `/settime`.

- Pi row: unchanged path — `clock_settime` right away.
- `/dev/ttyUSB*` rows: the service writes a one-shot marker
  (`/var/lib/meshcore/settime-request.json`, atomic tmp+rename) and answers
  `{"queued": true}`. The engine's next cron run consumes it: it re-probes
  the port anyway, so the role decision (MeshCore 869 MHz vs MeshCom
  433 MHz) uses the fresh live classification with the persisted `ports.json`
  fallback (F7) — robust against USB renumbering. Under the normal per-port
  flock it sends `time <epoch>` (MeshCore) or `--settime yyyy.mm.dd hh:mm:ss`
  in device-local time (MeshCom, UTC + UTC-OFF), then re-reads the clock
  ("clock" / "--pos") and shows "manual sync verified (Δ …)" in that row.
- New last row "local device time (this browser)": the visitor's own clock,
  live to the second via the ticker script — the source every button sends,
  so it has no button itself.
- The Pi system row is pinned to the top of the table at every sort order
  (`data-pin` handling in `SORT_JS`).
- A measured Δ of exactly 0 renders as `0s` (ports with no readable clock
  still show `—`).

The automatic lag sync (F8, MeshCore lag > `CLOCK_SYNC_LAG_S`) is unchanged;
a manual request just suppresses it for that one run. Regression suite:
`test-f24.py` (17 checks).

## F25 · Temperatures table — 2026-11-06

Sensor survey on the box first: the Pi 3 B+ has exactly **one** physical thermal
sensor — the SoC thermal zone (`/sys/class/thermal/thermal_zone0`, mirrored as
hwmon `cpu_thermal`). `vcgencmd measure_temp` and every `-m cpu|core|gpu|soc|pmu`
variant read that same sensor through the GPU mailbox (measured identical on the
box), `rpi_volt` is a voltage hwmon, and there are no 1-wire devices, no
`/sys/class/power_supply` entries and no temperature in the PiUPS+ data. So the
new **Temperatures** section shows a single row.

- Table `Source | Now | Abs min (UTC) | Abs max (UTC)`, everything in °C,
  sortable like all others; the min/max cells carry the recorded date+time
  under the number (`data-sort` keeps the columns numeric).
- Positioned after Clock & NTP, before PiUPS+ / Power (operator's choice).
- Reader: kernel thermal sysfs (millidegrees) first, `vcgencmd measure_temp`
  as fallback when no zone is readable; sane range −50…150 °C only.
- Absolute min/max are **permanent across reboots**, sampled every cron
  minute and stored in `/var/lib/meshcore/temps-ever.json` (same pattern as
  the nodes-ever / usb-state files); the file is rewritten only when an
  extreme actually changes, and deleting it resets the history.
- Future hardware with more zones gets its own rows automatically
  (`cpu-thermal` → "SoC", `gpu-thermal` → "GPU"; unknown zone types keep
  their kernel name).

Regression suite: `test-f25.py` (19 checks).

## F26 · Network interfaces table — 2026-11-21

"How do I connect to this box right now?" — a live snapshot of every
interface (operator's spec: one row per interface, IPv4 + IPv6, positioned
after the USB watchdog and before Storage).

- Source is iproute2 JSON (`ip -j addr show` + `ip -j route show`, one
  read each per run — same subprocess style as the timedatectl/vcgencmd
  reads). Two iproute2 JSON dialects are handled: MAC under `mac` or
  `address`, default route as `dst "default"` or omitted/null, protocol
  key `proto` or `protocol`, lease seconds under `valid_lft` or
  `valid_life_time` (iproute2 6.15 on the box omits them in plain JSON —
  then dynamic addresses just show `dynamic`).
- `lo` is dropped; any other interface (AP mode, tunnels, future add-ons)
  appears automatically. State comes from the `UP`/`LOWER_UP` flags
  (`UP` / `up, no carrier` / `DOWN`).
- Table `Interface | State | MAC | IPv4 | IPv6`; extra addresses stack
  inside a cell. IPv6 gets scope labels: **global** (2001::-style),
  **ULA** (fd/fc), **link** (fe80::). Dynamic addresses show their lease
  remainder ("lease 42 m 06 s") when the JSON carries one — the box's
  public IPv6 rotates every ~40 min, so this table is where you read the
  current one.
- The interface holding the default route (lowest metric) is tagged in
  its name cell; the footer shows the default gateway + source address
  and the grouped static routes — the Hamnet referrals get a
  `(Hamnet)` tag: `44.0.0.0/9, 44.128.0.0/10 via 192.0.2.1 dev eth0`.
- No state file by design: interface *history* is the USB watchdog's
  (F12) job; this section answers the question for right now.
- The cron ok-line grew a `net eth0=UP/192.0.2.10 wlan0=UP/…` tag.

Regression suite: `test-f26.py` (18 checks, both iproute2 dialects).

## F27 · Per-box overlay config — second-box rollout — 2026-11-23

The engine moved to the second station by config only — same code file, no
fork. `box-config.json` next to the script (same placement pattern as
`mesh-node-names.json`) optionally overrides: page `<title>`, the `<h2>`
station prefix, the four identity strings (MeshCore node name + QRG, MeshCom
unit name + QRG), `ports_glob` (e.g. `/dev/ttyACM*` for ESP32/CH340 CDC-ACM
adapters) and `www_dir`. Every key is optional and absent means the original
box's values — so the first deployment needs no file at all and its rendered
page stays byte-identical.

- The sysfs tty glob used by the USB tables/watchdog follows the configured
  serial family automatically (`ttyACM*` ports → `ttyACM*` in `/sys/class/tty`).
- F24's manual time-sync target validation (engine AND service) now accepts
  `ttyACM` ports next to `ttyUSB`.
- Config files are inserted verbatim into `<title>`/`<h2>` — authors keep
  them HTML-safe. Broken JSON or wrong shapes are ignored with a warning.
- Identity/branding values are deployment-private: they live on each box;
  the repo ships only placeholder examples in `deploy/` (see `deploy/README.md`).

Regression suite: `test-f27.py` (11 checks: defaults preserved, full/partial
overlay, broken config, ttyACM targets both sides, rendered page overlay).

## F28 · Nodes table opens sorted by "Last seen" — 2026-11-23

The merged nodes table's initial sort (what you see before any click) is now
**Last seen ascending = freshest first**, matching the order the engine
already writes the rows in server-side. The little ▲ indicator sits on that
column from the start; click behavior is unchanged (asc → desc → device
order, and "device order" now *is* freshest-first too). Every other table
keeps its first-column initial sort.

Regression suite: `test-f28.py` (3 checks).

## F29 · Manual node names inside the box config — 2026-11-23

Manual key-prefix → display-name resolution (until then only
`mesh-node-names.json` next to the script) is now also an **optional part of
`box-config.json`**: a `node_names` object maps 8-hex key prefixes to names.
The two maps are merged at load time, config entries winning over file
entries; either one alone works. Keys are normalized upper-case, malformed
shapes are ignored. Useful because many node names are public data (e.g.
from map.meshcore.io) while your local overrides stay on the box.

Regression suite: `test-f29.py` (8 checks: defaults, config-only, merge
precedence, key normalization, broken shapes, no F27 regression).

## F30 · Signal stairs in the live SNR column — 2026-11-23

Every live SNR reading now carries an 8-step **signal staircase** next to
the dB number: the full set of Unicode block glyphs `▁▂▃▄▅▆▇█`
(U+2581–U+2588) stands ascending in the cell; steps reached by the signal
are colored (same green/yellow/red bands as before), the remaining steps
are dim gray. Scale: −20 dB (roughly the SF12 decode floor) to +8 dB
(saturated link), 7 equal 4 dB steps, so full stairs at ≥ +8 dB and no
lit step below −20. The scale is box-overridable via optional
`bar_min`/`bar_max` numbers in `box-config.json`. The dB number, the
sort values and the Best/Worst history columns are untouched; rows
without a live value still show a plain "-".

Regression suite: `test-f30.py` (8 checks: glyph set, level mapping at
every boundary, overlay scale, bogus shapes, cell markup, untouched
best/worst).

## F31 · Node names deep-link to map.meshcore.io — 2026-11-23

Node names are links to the official MeshCore map
(`https://map.meshcore.io/?public_key=<full key>`, new tab) — but only for
nodes whose FULL 64-hex public key is known locally. The dashboard engine
only sees 8-hex key prefixes, and the map's API has no prefix query (its
frontend opens popups for full keys only), so a local key map
`/var/lib/meshcore/mesh-keys.json` (prefix → full key) does the join.
Nodes never published on the map keep their names as plain text — their
identifiers are never invented or sent anywhere.

`mesh-keymap.py` (new companion script) refreshes that map: it streams the
map's public node list (no partial query exists, so it is the full list —
~19 MB gzipped), keeps only prefixes seen in nodes-ever.json and writes
`mesh-keys.json` plus `keymap-status.json` (last run: OK / SKIPPED / FAIL +
detail incl. transfer and file size). Triggers: the dashboard button
"⟳ Update node lookup data" (confirm dialog warns about the 19 MB; the
time-sync service gained a `POST /keymap-update` route with single-flight
and a 15-minute cooldown — refusals also land in the status file) or a
manual `mesh-keymap.py` run. Below the neighbors table the page shows
"Last node lookup: <UTC> — OK (73815 nodes scanned, 8 keys stored,
19.1 MB transfer, file 0.6 KB)". Optional box-config key `node_link_url`
customizes the link template (""/false = links off).

Regression suite: `test-f31.py` (17 checks: key-map loading/normalization,
link templates incl. overlay off/custom, name-cell markup with escaping,
lookup-label states, table integration, helper status-only CLI, streaming
gzip parse against a local fixture). `test-services.py` t10 covers the
route: spawn, 409 single-flight, 429 cooldown, SKIPPED status write.

## F32 · MeshCom Neighbors table — 2026-11-23

A second neighbors table for the MeshCom (433 cm) side, right below the
MeshCore one: Station · Last heard · live SNR (stairs) · Best/Worst SNR ·
Sightings, sortable, newest first, `GW` badge for stations that answered
as gateway. Source is the MeshCom console command `--mheard` (firmware
4.40a answers `[MH] call=... snr=... age=... gw=Y` key=value lines; older
firmware yields an empty table instead of failing). The device only keeps
a 12 h window and forgets on reboot, so the engine mirrors its own
all-stations-ever state in `meshcom-nodes-ever.json` (first/last heard,
sighting count without double-counting the same heard event, best/worst
SNR) — same pattern as nodes-ever.json on the MeshCore side. The live SNR
column comes from this run's reply; stations older than that show "-".
Note: `--mheard` lists directly RF-heard stations only — mesh-relayed
traffic does not appear.

Regression suite: `test-f32.py` (18 checks: --mheard parsing incl. units
and garbage, ever-state merge/dedup/gw stickiness, table markup and
ordering, section gating, sort init). `test-f21.py`/`test-f28.py` adapted
to the new template slot and sort init.

## F34 · USB serial strings + chip MAC in the tables — 2026-11-28

Every tracked USB device exposes a serial string in `/sys` — the engine now
surfaces it. The "USB serial devices" table gained a **Serial / MAC** column:
ESP32-S2/S3/C3 boards with native USB (USB-Serial/JTAG) expose the *chip MAC*
as that string, shown as-is and labeled by tooltip; bridge chips (CP210x,
CH9102...) expose their own chip serial instead — the ESP behind a bridge
never reveals its MAC over USB, so those rows carry the chip serial (or "-"
if none) with an explanatory tooltip. This also tells at a glance which
boards can be flashed by esptool without pressing BOOT (see the F12-family
watchdog section for the same identity strings: watchdog Details now append
`SN <serial>`, so a hub-less stick like an SDR receiver is identifiable too).

Regression suite: `test-f34.py` (10 checks: MAC regex shapes, MAC vs. bridge
cell wording, bare-hex normalization, HTML escaping, header position, and
the watchdog `SN` detail on a synthetic /sys tree).

## F33 · Gzipped full-list snapshots for the node key lookup — 2026-11-28

The key refresh (F31) used to throw the ~19 MB public node list away after
extracting the handful of matched keys. It now keeps the complete reply as a
dated snapshot: `<state-dir>/keymap-snapshot-YYYYMMDD-HHMM.json.gz`. The raw
bytes are teed to a `.part` file while parsing, and the snapshot goes live
only after the whole run validated — HTTP 200, gzip decompressed cleanly to
EOF (a truncated stream would otherwise look fine mid-flight) and at least
one node parsed; an uncompressed reply is compressed on the way in so the
snapshot format stays uniform. A failed run never touches existing snapshots
or keys. After a successful swap the two newest snapshots are kept (rollback
copies), older ones pruned. `keymap-status.json` gained `snapshot` +
`snapshot_bytes`, and the dashboard detail line shows the snapshot size.

Regression suite: `test-f33.py` (13 checks against a local HTTP fixture:
happy path, truncated and corrupt gzip, empty array, uncompressed reply,
pruning, dated-name format/sort). `test-f31.py` adapted to the tee signature.

## F35 · Automatic node names from the map lookup — 2026-11-28

The F31/F33 lookup already sees every node's advertised name (`adv_name`)
while scanning the list — it now keeps it for the prefixes we care about in
`<state-dir>/mesh-names-auto.json`. Name resolution priority in the engine:
**auto names (map) < mesh-node-names.json < box-config `node_names`** — the
manual maps still win, the auto map only fills the gaps, so previously
"-"-only rows with a known map entry get labeled automatically. Nodes that
are not published on the map stay nameless (nothing is invented). The
lookup detail line gained a `names stored` count.

Regression suite: `test-f35.py` (7 checks: priority chain, silent missing
map, corrupt map warning, case normalization, table integration).

## F36 · Network self-heal — 2026-11-30

The F26 network table shows an interface without an IPv4, but on 2026-11-29
it did that for 26 hours while nothing reacted (the brcmfmac chip stalled
after the router steered the AP onto a DFS channel; NetworkManager never
retried). F36 makes the engine act on the same snapshot: it counts the cron
minutes the tracked interface (`net_heal.iface`, default `wlan0`) stays
IPv4-less — a missing interface counts too — and past `after_min` (5) walks a
fixed repair ladder, one step per `cooldown_min` (10): **link bounce** (`ip
link down/up`) → **driver reload** (`modprobe -r brcmfmac_cyw`, `-r brcmfmac`,
`-r brcmutil`, then `modprobe brcmfmac` — the chain that actually fixed the
2026-11-29 stall) → **wifi reconnect** (`nmcli device connect <iface>` — the device form, so no
profile name is needed; `wpa_cli` sits on the allowlist but the current ladder does not use it).
At most `max_attempts` (6) and never more than the three
steps (F37 added an optional fourth rung, `reboot`, which is off unless the box
config asks for it); recovery closes the episode, resets the counters and, if something was
actually tried, counts one `healed`.

Privilege is deliberately narrow: repair argvs are executed as `sudo -n
<absolute path> …`, the binary must be on an allowlist (`ip`, `modprobe`,
`nmcli`, `wpa_cli`, `sleep`) resolved under `/usr/sbin:/usr/bin:/sbin:/bin`
(sudo runs with `secure_path`), and `sleep` happens in-process. The ladder is
fixed in the engine — `box-config.json` may only retune the thresholds and can
switch the feature off with `"iface": ""` — which is what the wired second box does
(the second box runs on eth0 and keeps its `wlan0` administratively down; the ladder is
WLAN-specific, so the feature is off there instead of bouncing the only uplink cable).

Step 2 removes both brcmfmac chip flavours before the core: `brcmfmac_cyw` (Pi 3B+ of
DK0MAV) and `brcmfmac_wcc` (Pi 4B of the second box), then `brcmfmac` and `brcmutil`. Each
flavour holds the reference, so `modprobe -r brcmfmac` alone fails with "Module brcmfmac is
in use"; and because modprobe also drops now-unused dependencies, a flavour removal always
takes the whole chain with it — that is the WLAN interface disappearing for a moment. Reloading
is one command: `modprobe brcmfmac` brings back the flavour matching the hardware (verified on
both boxes).

Visible on both outputs: a note under the network table (outage in red with
its duration, then the last attempts with their exit codes; nothing at all in
normal operation), a `net-heal …` tag in the cron ok-line, and the state file
`<state-dir>/net-heal.json` (written atomically, attempts kept for
`keep_min`).

All three rungs have run on real hardware: level 2 was the 2026-11-29 repair itself, level 3 was
drilled deliberately on 2026-12-01 by pre-setting `episode_attempts: 2` in a throwaway state file —
`nmcli device connect wlan0` returned 0 and drove a full re-activation (ip-config → ip-check →
secondaries → activated, fresh DHCP, same lease) for a few seconds of blip on a healthy link.

Regression suite: `test-f36.py` (43 checks: IPv4/absent/gone detection,
overlay thresholds and junk fallback, `{iface}` substitution, allowlist
rejection, `sudo -n` + absolute path, counting/cooldown/escalation/ladder
exhaustion, recovery bookkeeping, stale and corrupt state files, broken
iproute2 guard, note + ok-line rendering, section order, ladder safety).

## F37 · Reboot policy — 2026-12-02

`apt-daily-upgrade` installs updates on this box by itself, but nothing ever
booted them: at 44.8 days of uptime the running kernel (`6.18.50+rpt-rpi-v8`)
was 26 days behind the installed one (`6.18.60+rpt-rpi-v8`). Debian/Raspberry Pi
OS has no `/var/run/reboot-required` flag, so F37 derives pending-ness itself:
the newest directory in `/lib/modules` vs. `os.uname().release`.

The one rule on a box nobody can reach after a power-off — Pi 3B+ has no
Wake-on-LAN, and the PiUSV+ (firmware `v0.1.6 klu`, registers `0x00`/`0x01`/
`0x02`/`0x10` only, read over I²C on 2026-12-02) has no wake register — is
**never a shutdown, only a reboot**. Enforced in three independent places,
because the root power on this box belongs to an *account* (the box's own user, used by
people and by KI agents alike), not to a person:

1. `sudoers` (`/etc/sudoers.d/90-meshbox-no-shutdown`, mirrored as
   `deploy/sudoers-meshbox-no-shutdown`) refuses `poweroff`/`halt`/`shutdown`
   for the service account. The negations must sit **in the same rule as the
   `NOPASSWD: ALL` grant** — sudo matches last, so a separate deny file would
   be overridden. Verified live: the three calls now answer "not allowed".
2. The engine has exactly one power command, the constant `REBOOT_CMD =
   ("systemctl", "reboot")`, reachable only through `reboot_execute()`. It is
   not on the F36 command allowlist (`systemctl` there would also open
   `poweroff`/`halt`), and `reboot_cmd_safe()` refuses anything that smells of
   a shutdown — including `systemctl poweroff`, `shutdown -r now` and
   `systemctl reboot;poweroff`. `box-config.json` tunes thresholds and the
   window; it can never supply a command.
3. `test-f37.py` scans engine, `deploy/` and `web/` for shutdown commands in
   command position and fails the build — the rule cannot be quietly weakened
   later.

Two ways to reboot, both with the same guards: a **pending kernel** reboots in
the maintenance window (`"window": "Sun 03:15"` UTC = 04:15 CET / 05:15 CEST,
tolerance 90 min, a missed window is *not* made up on the next opportunity), and
the **F36 ladder gets an optional fourth rung** (`net_heal.reboot_as_last_resort`)
for the case where all three network repairs failed — which is exactly the
2026-11-29 stall: a reboot around minute 35 would have healed it by itself.

Before any reboot the gates must be green, and an unreadable value counts as
red: the tracked interface must carry IPv4, no self-heal episode may be running,
the piups log must be fresh (`max_stale_s` 120) and `U_Bat` above `bat_min_mv`
(3800 mV — boot peak comes from the battery), the SoC below `soc_max_c` (70),
and `/` above `min_free_mb` (150). The budget is per state file: `max_per_week`
(1) reboots in a rolling 7 days, at least `min_interval_h` (20 h) apart,
`max_reboots_per_episode` (1) in one self-heal episode. Everything ships
`dry_run: true`, so a box only announces what it would do until somebody
flips that key.

Visibility: `<state-dir>/reboot.json` (pending kernel and since when, window,
blockers, every reboot) plus `reboot-marker.json`, written and flushed
**before** the command; the next boot pairs with it, and a boot without a
marker is logged and shown as **unexpected boot** (red) — that is how a power
cycle or a colleague's manual reboot reaches the page. A new "Reboot policy"
section on the page shows window/budget/mode, the pending kernel, what blocked
it and the recent boots; the ok-line carries a `reboot-policy …` tag only when
there is something to say. A requested reboot runs at the very end of the cron
pass, after page and state files are written.

What the first live drill on DK0MAV (2026-12-02) actually showed. The drill
moved the window two minutes ahead and the engine rebooted itself, as planned —
and the box then rebooted at every boot, one cycle per ~45 s, until no path
answered. Reading the logs afterwards settles the question of who did it:

- The engine issued **exactly one** reboot (`reboot: now (policy)` 15:53:08
  UTC) and paired the boot that followed correctly (`policy boot detected`,
  pending kernel cleared). Every later boot ran one engine pass and asked for
  nothing. **The loop was not the engine** — it was the belt-and-braces
  hardening that had been armed the same afternoon, see below.
- Date of the hardening down: the panic sysctl file left `/etc/sysctl.d` at
  15:55:48 UTC, so every boot after that started with `kernel.panic = 0` and
  still reset — and the storm ended about twenty seconds after `watchdog` was
  stopped, disabled, masked and `/etc/watchdog.conf` moved away (16:07:31 UTC,
  last storm boot logged 16:07:10). The watchdog service is what drove the
  resets; which part of it fired (device timeout, or one of the soft
  conditions during a busy boot) is not proven and the file is gone.
- The boot journal cannot help here: without an RTC every boot starts with a
  stale clock, and journald merges those boots into one (`--list-boots` showed
  a single boot). Evidence has to come from the engine log and file
  timestamps — worth knowing before planning the next drill.

Four ordering rules came out of the review afterwards; all are real bugs, none
of them caused this loop, all are guarded by tests now:

- **The budget entry goes to disk before the command, never after it.** A
  budget entry written *after* `systemctl reboot` is lost, because the shutdown
  kills the process first, and the next boot then sees an empty budget inside a
  window that is still open (t35).
- **A reboot that did not change the running kernel is never repeated.** The
  new boot compares its own `os.uname().release` against `reboot_attempt` in
  `reboot.json`; when the new kernel was not picked up, the box logs
  `the reboot … changed nothing … needs a human`, blocks further reboots for
  that kernel and leaves the pending kernel visible (t36, t37). Repeating a
  reboot that demonstrably does nothing is how a maintenance feature becomes a
  reboot loop.
- **A boot is paired by the marker, not by clock arithmetic.** `boot started =
  now - uptime` is worthless in the first minutes on a box without an RTC: the
  clock is still wrong until `mesh-time-sync` has run. Pairing now asks "is the
  marker still fresh, and does it name the boot we saw last?" (t40).
- **A reboot needs an address the box is guaranteed to come back under.** The
  drill answered the DHCP question empirically: after the reboots the router gave
  the box a different address (`198.51.100.20` → `198.51.100.24`) and both access
  paths were lost at once. So `box-config.json` must name the address that is
  reserved for the box's MAC at the DHCP server (`reboot.reserved_v4`). It is a
  hard prerequisite in two places: the policy gate blocks with *no reserved
  address configured* / *this box does not use the reserved address*, and
  `reboot_execute()` refuses every request that reaches it — policy or F36
  ladder rung 4 — when the key is empty (t39). Default is empty, so a fresh box
  cannot reboot until somebody has made the reservation. On DK0MAV that means
  reserving `02:00:00:00:00:02` → `198.51.100.20` at `198.51.100.1` first.

Belt-and-braces hardening around it (no software can boot a box that is
powered off, so a lockup must reset the SoC instead of standing forever):
`/etc/sysctl.d/95-meshbox-panic.conf` (`kernel.panic = 10`,
`kernel.panic_on_oops = 1`) and the BCM2835 hardware watchdog
(`deploy/watchdog-meshbox.conf`, `watchdog.service`, timeout 120 s) — mirrored
in `deploy/`. **Rolled back on DK0MAV on 2026-12-02 and it was the hardening
that drove the loop** (sysctl file → `/root/95-meshbox-panic.conf.disabled`,
`/etc/watchdog.conf` → `/root/f37-off/`, `watchdog` stopped, disabled and
masked): the storm outlived the panic reboot by twelve minutes — boots after
15:55:48 UTC came up with `kernel.panic = 0` and still reset — and stopped when
the watchdog service came down. On a Pi 3 B+ that also drives two serial radios
there is little margin between "boot is slow" and "watchdog thinks this is a
lockup", so on this box the service converts a slow boot into a reset storm, and
a reset storm on a battery-backed box costs a DHCP round it may not win. This
hardening therefore stays opt-in and needs a re-prove on a stable box: a
watchdog only makes sense with the soft conditions off (or far higher
thresholds), a timeout well above the measured boot time, and one drill that
measures return-to-service instead of assuming it. With `panic_on_oops = 0` a
kernel oops is still logged and only a real panic stops the box, which is the
safer default.

Regression suite: `test-f37.py` (103 checks: kernel-version ordering, installed
vs. running detection, window arithmetic and the tolerance band, every health
gate and the "unreadable = wait" rule, budget/interval, the command validator,
marker written before the command, `sudo -n systemctl reboot` as the only call,
budget re-check at execution, budget entry on disk before the command, boot
pairing (clock-skew tolerant, the box has no RTC) vs. unexpected boot vs. stale
marker, the ineffective-reboot guard, the reserved-address prerequisite,
decision-log throttling, ok-line and page rendering, the fourth ladder rung with
F36 unchanged, and the repo-wide shutdown scan).

## F38 · Header facts block + the "Next reboot …" line — 2026-12-02

Asked for while reading the storm logs of 2026-12-02: the page said *Started
2026-12-02 18:16:26 UTC (3 h 18 m ago)*, but nothing on it said whether a reboot
was coming, when, or why not — and while the box was rebooting every minute that
was the one question. The old header was three loose text lines (h2 identity,
Started, Updated) and the "Reboot policy" section only appeared while F37 was
enabled, so a disabled policy was simply invisible.

**Layout.** The identity text and the two clock lines became rows of one small
table (`table.kv`, centered, same borders/colours as the sections below):
`MeshCore | Amateurfunk Peine FTZ | 869.618 MHz`, `MeshCom | DK0MAV-12 … |
433.175 MHz`, `Started`, `Updated`, `Next reboot`. The `<h2>` keeps only the
station name. Values keep ticking in the browser: the server writes the instants
into `<meta name="started">` / `<meta name="updated">` /
`<meta name="next-reboot">`, the ticker IIFE fills the spans (`Started`,
`Updated`) and now also `#nextrb-in` with `(in 3 d 5 h)` — the same `human()`
formatter as the ago-values, so the countdown tier matches the page.

**The answer, not a date.** A reboot needs a pending kernel *and* an armed policy
*and* green gates, so `next_reboot_at()` returns a state plus a label instead of
a timestamp, and both the header and the policy section call that one function —
they cannot disagree:

| situation | header line |
|---|---|
| nothing pending, nothing recent | `not planned (no kernel pending)` |
| a reboot is still inside `mark_keep_min` | `not planned (last reboot 3 h 21 m ago)` |
| policy off / no state file | `not planned (policy off)` |
| pending, outside the window, budget free | `2026-12-13 03:15 UTC (in 3 d 5 h)` — minute slot, no fake seconds |
| pending, inside the window, gates green | `2026-12-06 03:20:00 UTC — in the window Sun 03:15 UTC` + live countdown |
| pending, inside, gates red | `held: U_Bat 3712 mV < 3800 mV; …` — **no** countdown |
| pending, outside, budget spent | `held: 1/1 reboots in the last 7 d, first open window 2026-12-20 03:15:00 UTC` |
| ineffective reboot recorded (F37 2b) | `needs a human (a reboot for this kernel changed nothing)` |
| `dry_run: true` | the same lines with a `(dry-run)` suffix |

Colours on the label: green armed/planned, yellow dry-run, grey off, red stop —
the header is readable from a phone at a glance, the details stay in the section.

**Details as tables.** The policy block is now a two-column facts table (Policy,
Never shutdown, Reserved address, Next reboot, Pending kernel, Blocked by), and
the boots the engine saw are a sortable `#tbl-boots` table (`When (UTC) | Kind |
Reason | rc | Boot started`), newest first, `unexpected` in red, with both clocks
in the row: the engine's wall clock at detection and the boot's own start time —
which during the storm differed by minutes, because the box has no RTC.

**Tests**: `tests/test-f38.py` — 33 checks: every state above (t1–t10), the ISO
format is the one the page already uses (t10), escaping of blocker text so a
blocker can never inject markup (t12), no shutdown word in any label — the F37
rule applies to prose too (t13), the meta tag only exists when something is
scheduled (t14, t15), the section renders even with `reboot_st=None` (t15), the
boots table structure (t16) and `node --check` on the extended ticker (t17).

## F39 · Boot guard — boot history, rescue lock, journal hardening — 2026-12-02

The storm of 2026-12-02 (≈13 resets in 13 min) had two blind spots. First, the
software: the F37 engine logged exactly one reboot and stopped — the repeats came
from the `watchdog` service — and with `reboot.enable=false` a boot was not even
classified: `reboot.json` still told the pre-storm story afterwards. Second, the
forensics: journald syncs every 5 min by default, and a box reset every ~45 s
never reaches the next flush, so the journal showed almost nothing about the
boots that actually died.

**Boot history (engine, always on).** `boot_guard()` runs every cron minute
*whether or not F37 is armed* and keeps `boot-history.json` (fsynced, atomic,
capped at `keep_boots=60`): one entry per boot — boot id, start (derived from
`/proc/uptime`), lifetime, and whether the clock was still unsynchronised when
it was recorded. Lifetimes come from boot durations, never from wall-clock
arithmetic: this Pi has no RTC and its clock is wrong in exactly the first
minutes a storm would have to be judged in.

**Rescue lock.** `min_boots=3` boots whose durations add up (plus
`gap_margin_s=60` detection lag) within `window_min=20` = storm →
`rescue.lock` is written and every automatic reboot is refused: F37 gates can
be fully green and `reboot_execute()` still answers `-6`, and the F36 ladder's
fourth rung is handed the same lock. Getting out: a human deletes
`rescue.lock` — that decision holds (`storm_at` watermark in the history: the
same evidence does not re-lock, only a *new* short boot does) — or the box
auto-clears after `auto_clear_min=120` without any further boot, because a
relocation power-cycles a box on site and nobody there can delete files. The
page shows all of it: a red RESCUE block naming the file to delete, a Boot
guard facts row, the boot-history table (`Boot started | Lived | boot id`,
unsynchronised clocks in red), and the header says
`needs a human (boot storm: rescue lock in place)` — with a countdown as the
only thing a locked box must never show.

**Journal on the SD, evidence on the stick.** Checking the setup found the real
explanation for the blind forensics: Raspberry Pi OS ships
`40-rpi-volatile-storage.conf` with `Storage=volatile` — the journal had lived
in RAM the whole time and was gone at every reboot, so not even the boots that
lived 10 minutes had left journal entries. `deploy/journald-99-meshbox.conf`
(named to sort after the distro drop-in) sets `Storage=persistent` and closes
the sync hole for the storm case: `SyncIntervalSec=30s`, `Compress=no`,
`SystemMaxUse=64M`, `SystemKeepFree=256M`. Putting journald *on* the USB stick
was considered and rejected: wear follows written bytes, not flush frequency,
and the stick is removable (`nofail`). What is always complete is the
*previous* boot, so `boot-journal-snapshot.py` (oneshot unit, ordered after
the stick mount) archives `journalctl -b -1` per boot to
`/var/log/piupsmonitor-logs/boots/` and appends one line per boot to
`boot-list.log` — a boot counter on a second, physically separate medium,
pruned to the newest 12 snapshots. The stick mount itself moves from
`data=writeback` to `data=ordered` (fstab + drop-in): a few KB per sync for a
medium that must survive hard resets.

Deliberately **not** in this feature: `panic_on_oops`/watchdog hardening stays
off until the return-to-service drill has been *measured* — the same switches
that recover a lockup also turn a busy boot into a reset, and every reset on
this battery box costs a DHCP round it may not win.

**Tests**: `tests/test-f39.py` — 51 checks: recording and capping the history
(t1–t5), duration arithmetic incl. killed-mid-pass boots (t6), arming on the
third short boot (t7), `reboot_execute` refusal `-6` with a green-gate config
(t8), manual out via `rm` + watermark (t9), auto-clear (t10), lock stays while
the evidence is unchanged (t11), no countdown in the header while locked (t12),
storm shouting in the ok-line even with F37 off (t13), the page with `F37 off`
but guard on, calm and locked (t14), config overlay incl. off switch writing
nothing (t15), fsync/atomicity of both files (t16), F36 ladder honours the lock
(t17), the snapshot service against a fake journalctl incl. stick-away boot and
pruning (t18), deploy artifacts carry the plan: `Storage=persistent` undoing
the RPi OS default, mount data=ordered, unit ordering (t19).

## F41 · Package source over Hamnet (apt-cacher-ng) — cache host and box live since 2026-12-05, Hamnet lane still waiting for the port-forward

The box sits at its site without internet, and its apt index was 28 days old when this
feature was planned — the F37 policy can only reboot for a kernel it is able to download.
Plan: `DK0MAV-Apt-Cache-Hamnet-Plan-F41.md`. Two constraints shaped the design: **no
encryption on the Hamnet path** (AFuV § 16 — apt stays plain `http`, integrity comes from
the signed `InRelease`, not from TLS), and **Hamnet must not become an internet provider**
— so the box gets one package destination, not a way out.

**Live since 2026-12-05** (cache host + box; only the airOS port-forward is missing, so the site
lane has never carried a byte yet). Measured, not assumed: the three repositories answer 200
under their own cache namespaces while a foreign host and the archive root answer **403**, and a
CONNECT attempt dies without a tunnel; `acngtool printvar` (one variable per call — several in
one invocation is a syntax error, not a feature) confirms `ForceManaged=1`, an empty
`PassThroughPattern`, `MaxDlSpeed=400`, `ExThreshold=14`. The first `apt-get update` through the
cache pulled 20.8 MB in 110 s and moved the index from 28 days old to fresh, which is the whole
point of the feature. One real bug fell out of the nft dry-run: the MSS clamp has to match
`ip daddr @hamnet` in the output hook — the SYN/ACK travels *to* the peer, so with `saddr` the
rule could never have matched. The suite grew a check for exactly that (t7, now 69 checks).

**One lane, one cache host** (decided 2026-12-04). A Pi on the home LAN runs
apt-cacher-ng; from the Hamnet it is reached through a port-forward on our gateway node
(the airOS TLS certificate `CN=UBNT-<radio mac>` proves which radio answers at which 44
address). A second lane on another host (`:3143`) was drafted and **rejected**: both lanes
hang on the same airOS node, so a second cache host would not have guarded against the
failure we actually expect (radio/backhaul) while doubling service, config and rules.
The address of the node the box itself uplinks to can never be a proxy target: its LAN side
is `192.0.2.0/24`, the box's own mesh-client net, so the traffic would arrive back at the
box (plan § 10.2). Addresses in this section are RFC 5737 placeholders — the real ones are in
the plan.

**Why a selector script exists** (the engine deliberately does not do this): apt has no
fallback list, `Acquire::http::Proxy` is a single value, and the right value depends on where
the box physically stands — in this house the LAN address is ~40x faster and costs no radio
time, at the site the local `198.51.101.0/24` is the *site's* LAN and only a 44 address reaches
anything. `deploy/meshbox-apt-proxy-select.sh` probes `/etc/meshbox/apt-proxy.conf`
top-down (`/dev/tcp` under `timeout`, python3 fallback — the box has no `nc`), writes
`/etc/apt/apt.conf.d/99-meshbox-hamcache` atomically and records the decision plus every
probe result in `apt-proxy.json`. Nothing is scheduled: the script runs inside the
maintenance window, and that window stays the only place packages are touched. When no
candidate answers it exits 1, **leaves the existing drop-in alone** (a stale address fails
fast and visibly, an emptied one would download past the cache without anyone noticing) and
says so in the state file.

**Artifacts** (`deploy/`, all five pinned by the suite): `apt-cacher-ng-meshbox.conf`
(install as `/etc/apt-cacher-ng/local.conf` *and* rename the stock `acng.conf` away — its
twelve `Remap-` lines merge, they do not override, so a drop-in cannot close them),
`apt-proxy.conf.example` (the two candidates), `meshbox-apt-proxy-select.sh`,
`apt.conf.d-99-meshbox-hamcache` (safe default: no proxy address, archives on the USB stick
because `/` has ~1.4 GB free and the F37 gate wants 150 MB of it), `nft-meshbox-aptcache.nft`
(source ACL on `44.0.0.0/9 ∪ 44.128.0.0/10` plus the home segments — **not** `44/8`, that is
the whole AMPRnet and includes Amazon's 44.255/16 — plus MSS clamp 1360 and a connection rate
limit, the two things airOS 6.3.24 cannot do). Disk control on the cache is `ExThreshold: 14`
+ `KeepExtraVersions: 0` + `MaxDlSpeed: 400`: apt-cacher-ng has **no** maximum-cache-size
directive, and inventing one in a config file would be worse than saying so.

**Engine view (read-only).** `load_apt_proxy_state()` + `render_apt_source_html()` add a
`Package source` block between the reboot policy and Storage: the active address, the
machine behind it (from `apt_source_names` in `box-config.json` — the engine ships the map
empty, because which machine hides behind an address is station identity), how old the
selection is, the age of the fetched index (red past
`APT_INDEX_WARN_DAYS = 40`, where the signatures start expiring), the cache host's free space
when the window recorded it, and each candidate with its probe result. The ok-line stays
quiet while the source works and says `apt package source unreachable (kept
203.0.113.30:3142)` when it does not. A missing record renders the hint instead of a hole: a
mechanism nobody can see is a mechanism nobody trusts.

**Tests**: `tests/test-f41.py` — 68 checks: candidate list exactly as decided, forbidden
targets absent (t1–t2); cache config closed by default (`ForceManaged: 1`, no CONNECT tunnel,
no upstream proxy) and limited to the three repositories the box's sources name (t3–t4);
age/version/rate bounds, no invented size directive, `ReportPage` kept so the daily expiration
keeps running (t5); nft in its own table with the Hamnet prefixes, no `44/8`, clamp and rate
limit present (t6–t7); selector tooling matches the box (t8); an all-dead run leaves apt
untouched and still records the evidence (t9); a live run selects, stops probing and writes a
dated drop-in (t10); index date read from the `Date:` header of the fetched `InRelease` (t11);
merge modes keep the earlier selection (t12); `--print` writes nothing (t13); the shipped
template carries no proxy address (t14); loader tolerates missing/corrupt/wrong-shape files
(t15); the page explains "the selector never ran" (t16); ok and dead records with their two
shout-levels (t17–t18); index-age arithmetic incl. junk and impossible months (t19); page
integration and the `None` switch (t20); ok-line silence vs. reporting (t21); and the guard
checks that nothing in the chain makes the box a router or installs an unattended job
(t22–t23); and a repo-wide privacy sweep (t24): this repository is public, so it may not
contain a site address (`192.168/16`, or a `44.x` host more specific than the public
aggregate prefixes), a real MAC or a machine name — every example uses the RFC 5737
documentation ranges and locally administered `02:…` MACs, and the real values live in
`box-config.json` on the box and in the plan on our NAS.

Deliberately **not** in this feature: no route, no interface and no NetworkManager change on
the box (it stays an endpoint), no `unattended-upgrades`, no `APT::Periodic`, no https anywhere
in the apt chain, and no release upgrade over Hamnet (1.5–2 GB — that stays a LAN job).

## F42 · Operating system section; package source moved up — engine live since 2026-12-05

User spec 2026-12-05: the page answers "what is this machine" before "how do I reach
it". A new `Operating system` block sits between the USB watchdog and Network
interfaces, and the F41 `Package source` block moved directly below it — one question
chain: what runs here → what is pending → where would it come from.

**What the block shows** (kv-table, same style as the package-source block): distro from
`/etc/os-release`, kernel + arch from `uname`, board model from
`/proc/device-tree/model`, memory available (MemTotal/MemAvailable), load 1/5/15,
systemd state (`is-system-running` + failed-units count, red on `degraded` or any
failure), **open updates** and the last `status installed` line from `dpkg.log`
(tail-only read; the row is simply absent on a box without dpkg). Deliberately not
repeated here: Started/uptime (header table, F38), zones/NTP (Clock & NTP),
temperatures (F25), disks (Storage F19), boot history (F37/F39).

**Open updates counter.** `apt list --upgradable` reads only the local index — no
network, the F41 rule stands — but it is still an apt process every cron minute
without a cache, so the count lives in `os-facts.json` and is recomputed at most every
`OS_APT_COUNT_TTL_S = 1800` (30 min, user's choice). A failing apt list keeps the
previous count; its age is always rendered, and a count older than two TTLs turns red
(that apt keeps failing is the fact, not the number). The row carries the F41 index
date on purpose: "7 pending, index 20261130" is only readable together.

**"When does apt run next?" — the static hint.** F41 decided the selector runs only
inside the maintenance window, never on a timer, so there is no schedule to compute
and inventing one would be a lie. The package-source block gained a `Maintenance
window` row built from the existing window config (`window_label`/
`last_window_start`/`next_window_start`, F37): inside the window it says **open now
(started X ago)**, outside it names the next slot with a countdown. Same honest
source as the header's `Next reboot` row.

**Tests**: `tests/test-f42.py` — 25 checks: page order OS < Package source < Network
interfaces (t1); the None switch and the empty-dict hint (t2); row rendering and
row-dropping for unreadable keys (t3); dpkg tail parsing incl. junk and missing log
(t4/t5); upgradable counting for both apt-list spellings, hint lines ignored (t6);
TTL cache: fresh means no runner call, expired recounts and rewrites (t7); a failing
apt list keeps the old count and two-TTL-old counts shout (t8); unknown-in-red and
"none" (t9/t10); services row shout rules (t11); window row open-now vs.
next-slot+countdown (t12); constants (t13); and every new function stays local — no
socket/http anywhere in their source (t14). Moving the package-source block broke no
ordering assertion in the F26/F36/F37/F41 suites.

## F43 · One table design — kv tables left-aligned, live since 2026-12-05

User spec 2026-12-05: the fact tables (Operating system, Package source, Reboot
policy, Boot guard — and since F38 the header facts table) rendered as compact
islands: `table.kv { width:auto; margin:0 auto }` centered them while every
sortable table spans full width from the left margin. The kv rule now matches
the page: `width:100%; margin:0 0 14px`. Labels and cells were already
left-aligned (`th,td { text-align:left }`); what got unified is the table box,
so the row borders of every section line up with the neighbors table. Numbers
keep their right alignment (`td.num`) — that part of the design is identical to
the sortable tables already. Deliberately not touched: kv's slightly smaller
font (13px) and padding — the fact rows carry longer prose than measurement
rows, the compact face is intentional.

**Tests**: `tests/test-f43.py` — 6 checks: the kv rule is full-width and flush
left (t1); OS and Package source render as kv tables (t2); Reboot policy and
Boot guard do too, against a live `boot_guard` state on temp files (t3); the
header facts table follows the same rule with no exception carved back out
(t4); `td.num` stays right-aligned (t5).

## F44 · Bootable mirror onto the second USB stick — live 2026-12-05, weekly timer enabled 2026-12-06

Plan: `DK0MAV-Vollspiegel-Backup-Plan-F44.md` (NAS), Baustein A. The box used to
be backed up by hand with „SD Card Copier" — which is **not installed** on this
system (no desktop packages), so the last copy on the stick came from a card
reader on another machine, and it was 5 weeks older than the whole F-series.
Worse: that copy carried the **same ext4 UUID and the same FAT volume ID** as the
running SD card, so `/dev/disk/by-uuid/<root uuid>` resolved to the *stick*, not
to the live root. Only the fact that `cmdline.txt` and `fstab` address partitions
by PARTUUID kept the box from ever mounting the wrong one. `--init` re-creates
both file systems with fresh IDs and distinct labels (`MIRRORBOOT`,
`rootfs-mirror`); `--sync` then refuses to run while the IDs collide again.

**Why this shape (all measured on the box, not assumed):** the Pi boot ROM reads
FAT only, so the first-stage chain (`bootcode.bin`, `start*.elf`, every DTB,
`config.txt`, `cmdline.txt`, `kernel8.img`, `initramfs8`) must stay on a vfat
partition — p1 cannot be merged into p2. The root needs owner/mode, symlinks,
hard links, xattrs and a journal, which FAT cannot express — so p2 is Ext4 and
the copy is a file copy, not a raw `dd`. Raw `dd` would also re-install the
*source's* 7.0 GB partition table onto a 13.9 GB target and copy a live,
mid-write filesystem. The msdos disk signature plus partition number **is** the
boot contract (`PARTUUID = <signature>-<number>`), which is why the script
rewrites the target's `cmdline.txt` (`root=PARTUUID=…-02`) and the target's
`fstab` after every run, from IDs read back out of `blkid`, with a read-back
check. Swap needs no partition (`Mechanism=zram`).

**Modes** — all idempotent, all safe to interrupt, the source is only ever read:
`--check` (gates + identity facts, writes nothing), `--layout --yes` (destroy: rewrite
the **target disk's** partition table into the two-partition shape — the one place a
whole disk is written, and only for a stick that is not the running system's disk, is
not mounted, and is big enough), `--init --yes` (destroy: `wipefs` + `mkfs.fat` +
`mkfs.ext4`, partition table untouched), `--sync` (the mirror run), `--fixup`
(re-target the two boot files inside the mounted trees), `--verify` (prove the boot
chain inside the mounted trees — both also useful with the stick in another machine),
`--selftest` (print the override surface).

**Gates** (each one is a check in the suite): target disk exists and has the
two-partition layout; the **live root is not on the target disk**; `sdb2` is
bigger than the used source space plus 1 GB headroom; the target is not mounted;
source and target share **neither** an ext4 UUID **nor** a FAT volume ID — this is
the state `--init` exists to heal, so only `--init` may enter it; no run while the
F39 rescue lock exists, while `apt`/`dpkg` is busy, or while uptime < 10 min;
`flock` against overlapping runs; partitions are addressed as
`/dev/<name>` only, **never** by UUID and **never** a whole disk device; **no
fstab entry** for the target, because a sick stick must not slow or hang the
box's own boot; no `shutdown`/`poweroff`/`halt` anywhere (F37 policy — the
`test-f37` scan covers this file too).

**A stick straight out of the packet is not a mirror target (measured 2026-12-06):**
a new 58.6 GB stick arrives as **one** big FAT partition — fine for holding a BIOS
file, useless as a mirror, because the boot contract needs p1 FAT as partition
**number 1** (`PARTUUID = <signature>-<number>`) plus p2 Ext4. `--layout --yes` writes
that shape: msdos, p1 fat32 512 MiB with the `lba` flag starting at 8 MiB, p2 to the
end — the geometry of the source card, so the mirror's `-01`/`-02` contract holds
identically. Its gates are stricter than the sync gates, not a relaxed copy: the disk
must not carry the live root, must not be mounted anywhere (a desktop automount is
enough to fail them), must be big enough for source + headroom + p1, no rescue lock,
uptime settled — and it **refuses a disk that already has the two-partition shape**,
because silently repartitioning a target that already looks right is how data
disappears; that case is `--init`'s business. A stick holding someone's files is
checked before any of this: copy it off, hash it, then let the gates have it.

A box with a graphical session needs two helper files, because udisks2 automounts
every partition it finds and the sync gate refuses a mounted target (rightly: the
mirror mounts and unmounts the target itself, and a mount it did not make is a mount
it cannot trust): `deploy/udev-99-meshbox-mirror.rules` hides the two mirror labels
from the automounter, `deploy/systemd-meshbox-mirror-10-target-disk.conf` names the
stick once (`MESHBOX_MIRROR_DST_DISK`/`_BOOT`/`_ROOT`) when the system enumerates it
as something other than `sdb`. The script never guesses a device.
That drop-in turned out to cover only half of the callers: it applies to the timer, not
to the command an operator types by hand, and `--verify` — „is this mirror bootable?" —
is exactly such a command. Measured: on the box where the stick is `sda`, a hand-typed
`--verify` went looking for `/dev/sdb1` and failed. So the target may also be named in
**the box's own config file** (`mirror_dst_disk`/`mirror_dst_boot`/`mirror_dst_root`,
see `deploy/box-config.example.json`), which every caller reads: an explicit
`MESHBOX_MIRROR_*` environment still wins (the units and the suite keep their
behaviour), a configured disk without partitions derives `<disk>1`/`<disk>2` so the
three names can never come from different places, and a value that is not a `/dev/`
name is ignored. Naming the wrong disk in a config file changes nothing that matters —
the gates still decide.

**Copy semantics:** `rsync -aHAXx --delete`, **two passes per filesystem** (the
second closes the change window), `-x` never crosses a filesystem so `/proc`,
`/sys`, `/dev`, `/run` and the separately mounted log stick are excluded by
definition; `/lost+found` and the mirror's own record directory are excluded.
`rsync` return codes are captured per pass and tolerates 24 (files that vanished
while copying — normal on a live system). Afterwards `dpkg` database dumps are
copied **into the mirror**, then the boot files are re-targeted, the boot chain
is verified, both partitions are unmounted and checked read-only (`e2fsck -f -n`,
`fsck.fat -n`). The manifest stays on the **source** at
`/var/lib/meshcore/mirror-latest.json` (durations, rsync and fsck return codes,
target PARTUUIDs, engine md5, package count) so the engine can show it without
mounting anything. The mirror also carries a reconstruction record (block layout,
IDs, how to rebuild it) at `/var/backups/meshbox-mirror/`.

**Measured cost:** the stick hangs on USB 2.0 and writes at **2.2 MB/s**
(`dd … conv=fdatasync`, read-back 29.3 MB/s) — the plan's „4–8 min per full pass"
was off by an order of magnitude. And raw write rate is not the limit either: the
first real `--sync` copied at **0.6–0.8 MB/s effective** (rsync walks and creates
176 600 entries on a live 1 GB box), so the first full run is **≈ 3 h**, and even an
incremental weekly run has to stat that many files twice. Hence `TimeoutStartSec=6h`,
`Nice=10` and `IOSchedulingClass=best-effort` + `IOSchedulingPriority=7` in the unit:
the dashboard's cron minute must not be starved of the disk. `Persistent=true` catches
up a missed run after downtime. The timer is **enabled on the box that has the stick**;
where no target disk exists the units are installed but disabled, and `--check` then
correctly refuses to run at all.

**Not covered by the mirror:** the piupsmonitor log stick (a third stick, mounted
separately), and anything in RAM. It is also only as fresh as its last run. The
„boot without the SD" drill (plan Baustein C) has **not** run — the USB boot bit
is set (OTP 28 = `14ea61d8`, bit 28) and the SD keeps priority while present, so
the mirror cannot break a normal boot, but the restore path itself is untested.

**Tests**: `tests/test-f44.py` — 93 checks, and it drives the **real script**
through `MESHBOX_MIRROR_*` overrides (temp trees, fake `blkid`/`mount`/`rsync`
shims) rather than a model of it; `--verify`/`--check` are also exercised as real
sub-commands with stub `mount`/`umount` on PATH. CI runs it as its own step. The
`--layout` mode is covered by t41–t43 (its own gates, the exact `parted` geometry, and
the whole-disk write confined to one function behind `--yes`); t44 keeps the operator
hint pointing at `--layout`, t45 keeps the two helper files in step with the script;
t46 covers where the target devices come from — config-supplied names, environment
winning over config, `<disk>1`/`<disk>2` derivation, junk values ignored, broken JSON
survived, and a config naming the live root's disk still refused by the gates. The
first real run on the box and the numbers it produced are in the ops book, § 4.10
and the change history there: **9876 s** for the full mirror, **170–282 s** per
incremental run, boot chain proven (53 files on p1), target left unmounted.

**Fixed after that first run:** `--verify` and `--fixup` refused to work while the
stick was unmounted — „target is not mounted", rc 1 — which is exactly the state
the stick lives in and the state an operator checks from. Both modes now mount the
target themselves and unmount only what they mounted. `--check` additionally
reports the age of the last run (or „never been mirrored"): the realistic failure
of a weekly mirror is a run that quietly stopped happening, not a run that fails
loudly.

## F45 · Software version + git hash in the page footer — introduced 2026-12-05

**SemVer policy** (`MESHBOX_VERSION` in the engine, set with F45): **MINOR** goes
up with every deployed feature and **is** that feature's F-number (F45 → 1.45.0);
**PATCH** for fix-only deployments; **MAJOR** reserved for breaking changes of
the box-config or state-file contracts. The number lives in one place in the
code; FEATURES.md, CHANGELOG.md and the footer agree with it (suite checks the
semver shape and that the number actually renders).

**Footer**: the generated page now ends (as the last visible element, right
after the section footer, above the scripts) with
`meshbox v1.45.0 · git <hash> · github.com/sho81/meshbox`. The hash is **not**
compiled into the engine — the deploy writes `git rev-parse HEAD` into
`/var/lib/meshcore/git-rev.txt` (box-local, relocatable via box-config
`git_rev_file`), read fresh every run. A hand-swapped engine can therefore
never keep advertising an old commit; and anything that is not a 7–40 character
hex string renders as `unknown` — a footer that could lie shows no hash. This
also keeps the deployed engine byte-identical to the repo.

**Tests**: `tests/test-f45.py` — 17 checks (semver shape, footer position as the
page's last footer, content/href, hex acceptance + 7-char shortening, junk and
injection rejection, missing file, box-config relocation via a staged engine
copy). Old suites that format `HTML_TEMPLATE` themselves (`test-f21`, `test-f32`)
gained the `version_footer` argument.

## F47 · The backup mirror gets its own block on the page — introduced 2026-12-06

The F44 mirror had been running for four green cycles before anybody could see it: the
manifest sat in `/var/lib/meshcore/mirror-latest.json` and the only way to read it was a
shell on the box. F47 puts it on the page, in a **Backup mirror** block directly after the
Storage table it belongs to.

**Rows:** `Last run` (stamp + age, and **STALE in red** when nothing ran for more than
`MIRROR_STALE_S` = 8 days — the weekly timer plus jitter, so a dead timer is what this row
shouts about, because a backup that quietly stopped is the real failure mode); `Verdict`
(what the run actually proved: copy complete, both file systems clean, boot chain present —
or `FAILED` with the script's own recorded reason); `Duration of that run` (total plus the
per-pass breakdown, the numbers that turned the plan's „4–8 min" into a measured 2.7 h);
`Copied` (bytes from the running system, package count); `Mirror volume` (target size, and
the reminder that it stays unmounted between runs); `File systems after umount` (the two
read-only fsck return codes); `rsync passes` (each pass's return code: `=24` is explained as
files changing during the scan, anything else is called an **incomplete copy**);
`Reconstruction record` (where the package/block-layout dumps live inside the mirror).

**Gating, deliberately asymmetric:** no manifest and no mirror script ⇒ no block at all (a
box without a target stick stays empty. Script installed but no manifest ⇒ „installed, never
run" in red — a mechanism that exists but never ran has to be visible, the F41 lesson. A
truncated or wrongly shaped manifest is treated the same way: **no verdict beats a stale
verdict**, so the engine never renders the last good record as if it were current.

**Privacy:** the manifest identifies our media — ext4 UUIDs, PARTUUIDs, the engine hash.
None of it reaches the page: only dates, ages, sizes, durations and verdicts. `test-f47.py`
t11 asserts exactly that, because this block is the first place the F44 identifiers would
ever have appeared in public.

**Cost per cron minute:** one JSON read. Nothing is mounted, no subprocess, no network.
Both paths are box-config relocatable (`mirror_manifest_file`, `mirror_script`).

**Tests**: `tests/test-f47.py` — 36 checks, including the page-level gating and a staged
engine copy to prove the box-config keys. It also stops pinning the version to one number:
the suite asserts *minor == newest F-number documented in FEATURES.md*, which is the F45
policy itself; `test-f46.py` was relaxed to `minor >= 46` so a later feature cannot break an
unrelated suite.

## F46 · "Last SNR" for every row + separate stair/value columns — introduced 2026-12-06

User asks: why do only the first rows have an SNR, is the column named right,
and can the stairs align? All three were real gaps.

**Semantics**: the state entries gained a new field `snr_db` — SNR of each
node's/station's **most recent sighting**, written by both update functions on
create and on every newer sighting (guarded: an older re-served event never
regresses it; on MeshCom the value is stored even when the same heard event is
re-served and the sighting skip fires). The column is renamed **Last SNR (dB)**
and now fills **every** row, not just rows in this run's reply — that was the
answer to "only the first 5 rows have SNR": the old column showed *this cron
minute's* repeater list only. Values measured in this run render in full
signal colour with title "heard this run"; older values render dimmed with the
sighting minute as title. Pre-F46 state entries have no `snr_db` yet — they
show `-` until the next sighting (Adverts return within minutes).

**Layout**: the F30 stair and the dB number are now **separate `<td>`s** (bar
column centred via `td.snr`, value right-aligned) — one bar per row means the
bars stand exactly under each other; before, the variable-width "+12.34" text
next to the stair shifted rows horizontally. Both tables share one
**COLGROUP** (8 percentage columns summing to 100 %) so MeshCore and MeshCom
columns line up vertically; MeshCom gained the (empty) Node column and the
"Last seen" header to take part. SORT_JS initial sort: both tables now open on
column 2 ("Last seen").

**Tests**: `tests/test-f46.py` — 18 checks (state field create/overwrite/no-
regress on both sides, header order, live-vs-dim rendering, pre-F46 `-`,
colgroup identity + width sum, 8-cell MeshCom rows, JS init columns,
data-sort placement). Updated: `test-f28` (header/init strings), `test-f30`
(split-cell markup), `test-f32` (dim fallback replaces plain `-`, header
rename, init col 2).

## F48 · Kandidaten-Vollsonde: every apt candidate shows OK/NOK + ms — plus a manual probe button — introduced 2026-12-08

F41's selector stopped probing at the first reachable candidate, so as long as the LAN
cache answered, the page said `ok · not probed` about the Hamnet candidate — a dead
airOS forward only surfaced in the next window, when it already hurt. F48 turns the
Candidates row into the honest answer: **every candidate is probed every run**, and each
verdict carries a latency and, when it fails, a cause.

**What a probe is now (Festlegung B, HTTP roundtrip):** TCP connect **plus** a minimal
`GET /` against the cache root. *Any* HTTP status counts as reachable — apt-cacher-ng's
406 on `/` is the normal signature, so "OK" means "the cache service answers over this
path", not merely "port open". `latency_ms` is measured with `CLOCK_MONOTONIC`; failed
connects carry an error class: `timeout` (radio path dead?) vs `refused` (forward or
daemon gone) vs `connect`, plus `no http response` for a port that answers TCP but stays
mute. Timeout stays 3 s per candidate; the page renders `…:3142 OK 31 ms` green or
`…:3142 NOK (timeout 3.0 s)` red bold.

**What did NOT change:** selection semantics — first reachable candidate in list order
still wins the drop-in; the extra verdicts are diagnosis and never switch anything over.
And still no timer: probing happens in a window run, or under one deliberate click.

**State schema 2:** `probes[]` entries are always `{host, port, reachable, latency_ms,
http_code, error}` (no more `reachable: null`), and `probed_utc` says how old the probe
facts are (shown as "Probed 2 d ago" — between windows, staleness is its own truth).
Schema-1 records keep rendering the old `not probed` until a schema-2 run lands.

**The button (`POST /apt-probe`)** follows the F13/F24/F31 loopback-service pattern but
is deliberately powerless: `meshbox-apt-probe.service` runs **non-root** (DynamicUser,
ProtectSystem=strict, private /run/meshbox) on port 8091 and only ever runs the selector
in its dry `--json` mode — no drop-in write, no apt, no index download. `test-f41.py` t30
greps the artifacts for exactly the words that must not appear (the F37 `poweroff`
approach). Single-flight (409 while one probe runs) + **60 s cooldown** (429); every
press is journalled (`apt-probe manual: …`) and tagged once into the engine's cron-ok
line (`.apt-probe-manual-seen`), so the audit "who checked the radio path, and what did
it say" exists in both logs.

**Two books, deliberately separate:** the button's result lands in
`/run/meshbox/apt-probe-manual.json` (sidecar, gone on reboot — "no manual probe yet"
then), not in `apt-proxy.json`. The window run remains the authoritative selection
record; a Sunday probe must not rewrite it. The page shows both lines. The button is
only rendered where the box really has `/etc/meshbox/apt-proxy.conf` — on the cache host
itself (raspi-sdr) it would only ever fail, so there it is simply absent.

**Radio cost:** one TCP handshake + one small HTTP request per candidate per
run/press — a few packets; the cache host's nft rate rule (6/min) bounds it from behind
anyway. nginx gives the route `proxy_read_timeout 15s` (worst case 2×3 s + slack).

**Tests**: `tests/test-f41.py` 71 → **96 checks**: full probe despite an early winner
(t10), `--json` dry + parsable (t25/t26), 406-counts-OK against a live stub (t27),
rendering incl. schema-1 fallback and gated button (t28), once-per-timestamp cron tag
(t29), powerlessness scan of service+unit (t30), and **t31 runs the real service** with
env-relocated paths: probe answers, sidecar lands, second press → 429, apt files
untouched.

## F49 · Radio devices (ESP32): WLAN state, SSID and IP of every radio chip — plus site scan and SSH-only connect helper — introduced 2026-12-08

The page answered "how do I reach this station" only for the Pi's own interfaces (F26) — while
the **MeshCom units are themselves WLAN clients** holding IPs in the LAN, and a relocated box
could not see which networks even exist there. F49 closes both halves of the question.

**New section "Radio devices (ESP32)"** directly after Network interfaces: one row per radio
chip — `Station · USB · Rolle · WLAN · SSID · IPv4 · RSSI`. MeshCom rows come from `--wifistat`
(4.40a: three `;`-separated `[WIFI]` lines, detail line NOT pair-aligned — parsed per key, junk
self-heals); up green with SSID/IP/dB, down **red** with "last disconnect … ago" derived from
chip uptime − `last_disc_ms`, and a missing answer renders `unknown` rather than a guess.
MeshCore repeaters get their honest row too: `— kein WLAN (Repeater-FW)` (visibility, not a
data hole; chip ids stay in "USB serial devices"). Engine cost: one extra read-only query per
MeshCom port per minute (~1.5 s), inside the existing flock window.

**SSID site scan:** MeshCom 4.40a has no console scan (`--wifiscan` → "wrong command"), so the
list comes from the Pi: button → `POST /wlan-scan` → the **existing loopback service (8090)**
queues a one-shot marker (F24 pattern) → the engine runs `nmcli dev wifi list --rescan yes` in
its next cron minute and stores `wlan-scan.json` (SSIDs deduped to the strongest BSS; SIGNAL is
NM's 0–100 quality, **not** dBm). The page shows the list with the age of its facts ("last scan
… ago"). No minute-timer scanning on a connected interface; on a box without a working WLAN
interface (raspi-sdr: wlan0 administratively DOWN) the engine renders the honest line and **no
button**, and a queued-but-unmatched marker is dropped with a log line. Nothing in F49 ever
enables or reconfigures a radio — F36's assumptions stand.

**The hard security line:** connecting a chip to a WLAN is **SSH-only** via
`meshbox-wifi-set.sh <tty> <ssid> [--from-nm <conn>]`: password asked blind (`read -rs`) or read
from the existing NetworkManager keyfile — **never an argument** (history/`ps`/`proc/*/cmdline`),
transported via stdin to the embedded serial helper only, and the helper's own output plus the
journal line carry SSID/result/IP but never the password. Transaction inside the port's flock
window: `--setssid` → `--setpwd` → `--save` → verify via `--wifistat`. The browser path has zero
write access toward a radio: `test-f49.py` t11 greps engine, loopback service and both proxy
artifacts for the words `setpwd`/`setssid`/`wifiset` (F37's `poweroff` method), and the engine
never calls `--wifiset` at all — whether 4.40a leaks the PSK there is unresolved (open point),
so the prohibition stays until cleared.

**Cron log:** `wlan-dev …` tag fires only on state change (`.wlan-dev-last` sentinel) — chip
flaps land in the log, steady state stays quiet.

**Privacy:** real SSIDs live on the page/USB mirror (LAN mirror, ok) but **never in this repo**;
fixtures use `NET-A`-style names and RFC-5737 addresses.

**Tests**: `tests/test-f49.py` — 39 checks (parse up/down/junk, rendering incl. the Repeater-FW
row and invented-SSID absence, iface detection via `phy80211`, marker discipline, stubbed nmcli
dedup/errors, scan block states, flap tag once-per-change, the forbidden-word scans, a **pty
mock run** of the helper core proving password-via-stdin-only and secret-free output, and a
live service run for queue/single-flight/429/404). `test-f47` pin 48→49. `MESHBOX_VERSION` →
**1.49.0**.

## F50 · Two page areas: public read on :80, every write behind an mTLS admin listener on :8443 — introduced 2026-12-08

*(Names moved: F51 renamed the two files* **`meshbox.html`** *and* **`meshbox-admin.html`** *—*
*the text below keeps the names of that day.)*

The dashboard had one server and one page, so "make the page readable from Hamnet" and "the
page can set the system clock" were the same question. Four write controls hung on it: F24
(`POST /settime`, per clock row), F31 (`/keymap-update`), F49 (`/wlan-scan`), F48
(`/apt-probe`). F50 splits the areas and protects the write half **cryptographically, not by
IP** — an address allowlist would have made Hamnet and LAN two different rule sets and broken
the first time an address moves.

**One render, two areas.** `admin_only()` wraps markup in `<!--F50-ADMIN-START/END-->`,
`split_admin_areas()` returns both variants of a single render pass (no second template world,
no second read of the devices), and `publish_page()` publishes atomically (`.tmp` +
`os.replace`, mode preserved — the F22 contract, now per file). The admin page is the sibling
`neighbors-admin.html`, and `admin_out_path()` derives it from `HTML_OUT`, so `www_dir` on a
box or a redirected path in a test moves both areas together. `<body data-area="public|admin">`
plus a visible *admin area* badge say which variant a browser is looking at.
`PAGE_MODE=admin|public` publishes a single variant at `HTML_OUT` (harness knob); the default
`both` is what the cron minute does, and the cron log names the second file at the very end so
the classic `wrote <page>; …` substring stays intact.

**The write endpoints are gone from :80 — not "protected", gone.** `nginx-sites-enabled-default.conf`
and `lighttpd-mesh-dashboard.conf` carry no route to 8090/8091 any more: a POST to any of the
four paths answers **404**, from the LAN exactly as from Hamnet. A route that is "protected
twice, once free" would make the client certificate optional. The loopback services themselves
are untouched (self-tests, cron markers) and stay unreachable from outside because they bind
127.0.0.1.

**The admin page sits in the public doc root — so every public server refuses it by name.**
`admin_out_path()` writes `neighbors-admin.html` as the sibling of the public page, i.e. inside
the same doc root, and on the primary box the engine writes its page world-readable (`666`,
kept because two users write that file). File modes cannot close this: nginx and lighttpd both
read it as `www-data`, so any mode that lets one serve it lets the other. So the serving layer
refuses the name — `location = /neighbors-admin.html { return 404; }` on nginx,
`url.access-deny` on the lighttpd box (its `alias.url` is global, so the second listener on
:8080 is covered by the same line). That is the one weakness of a serving-layer fix — a third
public listener could forget it — which is why `test-f50.py` scans **every** public artifact for
the rule (t51) and proves the drill measures it (t52), including that the drill reads
`neighbors.html` and not `/`, because `/` answers a welcome page with no buttons on both boxes
and would be a false green.

**Admin area: nginx on :8443, the same artifact on both boxes.**
`nginx-mesh-admin.conf` (+ `nginx-mesh-admin-http.conf` for `log_format`/`limit_conn_zone`):
`ssl_verify_client on`, `ssl_client_certificate /etc/meshbox/pki/ca.crt`, `ssl_crl`,
`proxy_set_header X-Admin-DN $ssl_client_s_dn` (+ serial), `limit_conn meshadmin 8`. Not 443:
on the second box :443 belongs to stunnel4 (gmap planemap), and two boxes differing only in a port
number are the classic "works on one side only". Chosen by measurement, not taste — the
disposable lighttpd spike on the second box showed lighttpd 1.4.69 does client certificates and CRL
correctly (`ssl.verifyclient.ca-file` / `.enforce` / `.ca-crl-file`, revoked ⇒ `certificate
revoked`) but **cannot pass the client DN to the backend**, so the write audit would lose
*who* acted; nginx serves :8443 on both boxes instead. Pitfall recorded in both artifacts:
`89-skyaware.conf` ships a commented HTTPS example on :8443 — enabling it collides with this
listener.

**Own CA, one year, revocation by CRL.** `deploy/meshbox-pki.sh` (the only PKI artifact in the
repo — no key, certificate or CA ever goes in): Ed25519 CA (offline, passphrase-protected,
index-based so a CRL is possible), 395-day leaf certificates, box certificate per box, one
client certificate per admin device with PKCS#12 for import, `sign-csr` for keys generated on
the device, `revoke <serial|crt>` + re-issued `ca.crl` as the whole emergency path (target
< 5 min, no CA swap — a CA swap is only for a compromised CA). The NAS copy of the
workshop is the whole recovery set: the CA key (openssl stores it encrypted), `index.txt`
/`serial`/`crlnumber` + CRL, every certificate and the PKCS#12 files — which already are
the client keys, sealed with their device passwords. The **box** leaf keys are deliberately
not archived anywhere: `server` + `deploy-server` re-creates them in a few minutes and needs
no secret, so an encrypted archive of our own would only add a fourth passphrase and a
lockout failure mode to protect the cheapest thing in this PKI. No passphrase or password ever
appears in argv, and a password is checked before anything is signed: typed twice, at least
8 characters, never a value already used in the same run — the CA passphrase included, which
is exactly the value people re-type by habit for a device password. Box keys carry no
passphrase: nginx has to read them on reload, so they are protected by `root:www-data 640`
and by the ssh transport, not by a question the master process could never answer.
ARRL/LoTW certificates stay refused as a client credential (RSA-1024 roots vs.
Security level 2 on both boxes; a worldwide root would make every ARRL member an admin).

**Audit names the certificate holder.** Both write services log
`admin="CN=…" serial=…` per request (`_admin_id()`), and `admin=local` for a request without
the header — which is exactly the loopback self-test/cron-marker case. nginx' own access log
carries the same DN/serial; refused handshakes land in its error log and never become a request.

**Tests**: `tests/test-f50.py` — 48 checks in four layers: the *deployed* config shape (no
write route on the public artifacts, mTLS + CRL + DN header on the admin artifact), the engine
render (both areas published, public page free of all four endpoint words **and** of every
`<button>`/`fetch()`, split proven subtraction-only, `PAGE_MODE` knobs), a **stdlib mTLS
reproduction** (no certificate ⇒ handshake refused, foreign CA ⇒ refused, our certificate ⇒
served, caller identified by the verified subject), and the PKI helper end to end (CA, box
cert, client cert + PKCS#12, clientAuth EKU, revoke by serial, CRL content, revoked certificate
fails `openssl verify`, no secret in argv), the public-artifact rule that refuses
`neighbors-admin.html` by name (and the drill that measures it, on the real page URL rather than
the welcome page at `/`) — plus the hygiene scans for key material and device
addresses. `test-f22` follows the move into `publish_page()`, `test-f49` t14 accepts
`>= 49`, and `test-f47` t1 drops its hard version pin (it follows the feature log now, so the
next feature does not break it). `MESHBOX_VERSION` → **1.50.0**.

## F51 · Names the pages say what they are, a link between the two areas, and a CA the browser can verify — introduced 2026-12-09

F50 delivered the split, the first hour of use delivered the loose ends. Four of them,
one commit, because they are the same subject: what a person sees when they open the box.

**The files are named after the box, not after the first table on it.** `neighbors.html` →
**`meshbox.html`**, `neighbors-admin.html` → **`meshbox-admin.html`**, in the engine
(`PUBLIC_PAGE_NAME` / `ADMIN_PAGE_NAME`, and the `www_dir` overlay now derives from
`PUBLIC_PAGE_NAME`) and in every serving artifact. The old names are gone — no compat
redirect for a page that is one day old.

**The doc root leads to the dashboard.** Before F51, `http://<box>/` answered the
hand-written station welcome page and the dashboard lived one path deeper. Now
`location = / { return 302 /meshbox.html; }` on nginx and `mod_redirect`
(`^/mesh/?$` → `/mesh/meshbox.html`) on the lighttpd box; `index.html` stays reachable
under its own name, nothing was deleted. A pitfall for anyone editing these two files:
lighttpd's `url.redirect` needs `server.modules += ( "mod_redirect" )`, and the module is
enabled nowhere else on this box — without it the config parses, `systemctl` says active,
and the redirect simply never happens. Temporary **302** on purpose: a permanent one would
sit in every browser cache the day the name moves again.

**Both areas say what they are and link to each other.** F50's badge existed only on the
admin page and said nothing on the public one. `split_admin_areas()` now writes an
*area line* into both: `public area` (blue) with a link to the admin area, `admin area`
(yellow) with a link back to `meshbox.html`. The public page cannot know which address the
visitor typed — LAN or Hamnet — so its href is not built in the engine but by `AREA_JS`
from `location.hostname` (`https://<what-you-typed>:8443/`, with the host:port shown next
to the link); the admin link back is absolute (`/meshbox.html`) because the :8443 vHost
serves both files from the same doc root. `<title>` follows the same rule: box title
(`box-config.json`) plus the area, so the browser tab distinguishes the two pages.

**The certificate finding: an Ed25519 CA turned out unusable in Firefox — but the first
explanation for it did not survive.** The chain looked right everywhere — nginx served it,
`openssl s_client` said `Verify return code: 0 (ok)` after the CA was supplied, the leaf SANs
matched the address being visited — and Firefox answered `SEC_ERROR_CERT_SIGNATURE_ALGORITHM_DISABLED`.
That error is not about a missing trust anchor (then it would be `SEC_ERROR_UNKNOWN_ISSUER`).
The explanation written on 2026-12-09 — NSS has Ed25519 *certificate* signatures on its disabled
list — **is not a measurement**: the control experiment on 2026-12-11 ran the same chain builder
(`certutil -V -u V`, NSS 3.135) over an Ed25519 chain and reported `certificate is valid`, and it
reported the same over a leaf with a **deliberately corrupted signature** and over a leaf whose
signature was checked against the **wrong CA key**. That tool verifies no signature in this
situation, so it proves nothing in either direction. What is measured: the browser outcome (the
Ed25519 chain refused, the RSA chain accepted), the fact that the leaves carried **no key
identifier at all** (0 SKI/AKI extensions, so the chain is built by **subject name**), and a
same-named stale CA from the previous generation sitting in the browser store — with two
generations of "meshbox admin CA" in one store, name-based chain building is a live hazard.
Hence two changes that stand on their own: every leaf now carries
`authorityKeyIdentifier = keyid:always,issuer`, so the chain is built by **key**, and a CA
generation should use a distinguishable `CA_SUBJECT` so two of them never look alike. And the CA
is **RSA 3072 / SHA-256**, the **leaves stay ECDSA
P-256** — small, fast, and an ECDSA leaf under an RSA CA is what both nginx and Firefox
actually speak. Rehearsed with `deploy/meshbox-pki.sh` in a throwaway `PKI_DIR` before the
real ceremony: CA `sha256WithRSAEncryption`, leaf `id-ecPublicKey`, `openssl verify` OK.
Everything signed on 2026-12-08 was replaced (new CA key + certificate, both box
certificates, both client certificates and their PKCS#12 files); the Ed25519 set is filed
away as evidence, not kept live. This is also the reason the PKI helper's digests are
`-md sha256` now instead of `sha512`: one algorithm story from CA to leaf.

**Tests**: `tests/test-f50.py` grew t53–t55 (engine names, both public listeners redirect
the doc root, redirect target == what the engine publishes), t24b/t24c (area line: public
→ admin without naming a write endpoint, admin → public), and t51's rules are built from
the page-name constants so a rename in the engine without the artifacts — or the reverse —
goes red. `test-f27` follows the new defaults (`/var/www/html/meshbox.html`, base title
without the old "Neighbors" suffix) and its render checks now expect the area suffix in
`<title>`. The drill gained **A3**: the doc root really redirects to `meshbox.html` and
following it reaches a public page without a write control — measured, not read from the
config. `MESHBOX_VERSION` → **1.51.0**.

## F54 · The admin listener speaks TLS 1.3 and nothing older — introduced 2026-12-11

One line in one artifact — and the two measurements that make that line mean something rather
than decorate a config file.

**Measured first.** On 2026-12-11 `:8443` answered **TLS 1.3 and TLS 1.2** on both boxes
(`TLS_AES_256_GCM_SHA384` versus `ECDHE-ECDSA-AES256-GCM-SHA384`). TLS 1.0/1.1 were already
gone, and even that needed measuring twice: a modern workstation OpenSSL (3.5/4.x) refuses to
*send* those versions at all (`no protocols available`), so it can tell you nothing about the
server. Probing the second box with **its own** OpenSSL 3.0 answers an old offer with
`tlsv1 alert protocol version` (alert 70). That is also the proof that this vHost line governs
and that the distro `nginx.conf` — which on the second box still reads
`ssl_protocols TLSv1 TLSv1.1 TLSv1.2 TLSv1.3;` — does not reach `:8443`.

**The change:** `ssl_protocols TLSv1.3;` in `deploy/nginx-mesh-admin.conf`, previously
`TLSv1.2 TLSv1.3`. The distro files stay untouched on both boxes: measured inert for this
listener, and editing a package-managed file buys drift for nothing. Deliberately **not**
included: an `ssl_ciphersuites` pin (all three TLS 1.3 suites are fine, and pinning an order is
maintenance at every OpenSSL upgrade) and HSTS (this area is reached by address, never by domain
name — the header would be dead weight).

**The cost, accepted on purpose:** a client without TLS 1.3 can no longer reach the admin area.
Both admin workstations and any current phone browser speak 1.3; the public read side on
`:80`/`:8080` is plain HTTP and stays as it is. If a future admin client turns out to be
TLS-1.2-only, that is a reason to reopen this decision, not to quietly widen the config again.

**Measured after:** the drill grew section **F** — it forces `-tls1_2` and asserts that no
TLSv1.2 session appears, and forces `-tls1_3` and asserts a session whose chain verifies against
our CA. No client certificate is needed for this, because nginx asks for one *after* the
handshake (section B), so the protocol decision is measurable on its own. The alert number is
OpenSSL-version dependent (40 or 70) and deliberately not asserted. `tests/test-f50.py` grew
**t57** (exactly one `ssl_protocols` directive in the admin artifact, and it names `TLSv1.3`)
and **t58** (no directive naming any version below 1.3, **and** the drill must measure the wire
instead of quoting the config) — 58 → 60 checks.

**Deploy shape:** copy the artifact, then `nginx -t && systemctl reload nginx` **in one**
command — chained with `;` a broken config gets reloaded anyway. Rollback is the timestamped
copy in `/root/nginx-conf-backups/`, same pattern. The engine's **code** is untouched, but the
version still moves: the F45 policy is `minor == F-number of the newest feature`, and `test-f47` t1
checks that against the `## F<id> ·` headings in FEATURES.md — so a configuration feature bumps
`MESHBOX_VERSION` too, here to **1.54.0** (52 and 53 stay unused gaps, like F40). CI is what said
so: the first push of this feature failed `test-f47 t1`, because the commit promised "the version
stays 1.51.0" while adding an F54 heading.

**Out of scope here, planned as F53:** post-quantum. The hybrid key-exchange groups
(`X25519MLKEM768`) are already offered by the browser's NSS and are accepted by the box on
Debian 13, but the second box (Debian 12, OpenSSL 3.0) refuses them outright — that gap is an
OS upgrade, not a config line.

**Deployed the same day, and the deploy found a drift.** Measured afterwards, with the box's own
OpenSSL on the second box: `tls1`, `tls1_1` **and** `tls1_2` now come back as
`tlsv1 alert protocol version` (alert 70), `tls1_3` negotiates; from the workstation both boxes give
no session for `-tls1_2` and a verifying chain for `-tls1_3`. The drill measures **16/16 on each box**.
The finding: the second box's live file was **never** byte-identical to this artifact — it carries
`root /var/www/mesh;` because that box publishes its pages there (F27, `www_dir`). Installing the
artifact verbatim there answers **404** in the admin area, and only drill check C catches it. So the
one box-specific line is now named in the artifact itself, and the deploy procedure is: build the
variant, `diff` it against the live file (only the intended change may show up), then install.
