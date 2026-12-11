# meshbox — live dashboard for a MeshCore repeater on a Raspberry Pi

[![tests](https://github.com/sho81/meshbox/actions/workflows/test.yml/badge.svg)](https://github.com/sho81/meshbox/actions/workflows/test.yml)

Self-contained web dashboard for a [MeshCore](https://github.com/meshcore-dev/MeshCore)
amateur-radio repeater ("meshbox") on a Raspberry Pi: a cron job probes the repeater
over its serial console every minute and publishes a static, auto-refreshing HTML page
with everything you want to know about the box and its RF neighbourhood — one Python
file, only `pyserial`, no database, no JavaScript dependencies.

Built for the **DK0MAV mc²-Peine-Node** (869.618 MHz repeater + MeshCom unit on one
Raspi), but the engine only needs a MeshCore repeater on a serial port and a handful
of paths you can adapt.

**This repo is public, so it carries the mechanism and never the station.** Addresses in
the code, docs and tests are examples from the RFC 5737 documentation ranges
(`192.0.2.0/24`, `198.51.100.0/24`, `203.0.113.0/24`), MACs are locally administered
(`02:…`), and machine names are placeholders. Real addressing, host names and MACs live in
the box's own `box-config.json` and in the private plans on our NAS. `tests/test-f41.py`
(t24) fails the build when a site address (a `192.168/16` address or a specific `44.x`
Hamnet host) or a real MAC appears anywhere in the tree — Hamnet *aggregate* prefixes like
`44.0.0.0/9` are public facts about AMPRnet and stay.

## What the page shows

| Section | Content |
|---|---|
| **Header facts** | one small table under the station name: MeshCore identity + frequency, MeshCom identity + frequency, `Started` (system boot, live "ago"), `Updated`, and `Next reboot` — the same date format, either `2026-12-13 03:15 UTC (in 3 d 5 h)` or `not planned (no kernel pending)` / `not planned (policy off)` / `held: …` / `needs a human (…)` |
| **Neighbors** | merged table of every node ever heard: key prefix, name (deep-linked to the official MeshCore map when the full key is known), last seen (d/h/m), live SNR (with an 8-step signal-stair glyph), best/worst SNR, sightings. All-nodes-ever history survives reboots via a small JSON state file |
| **MeshCom Neighbors** | second table for the 433 cm MeshCom side, from the device's `--mheard` console reply: station (GW badge), last heard, live SNR (stairs), best/worst, sightings — kept as an all-stations-ever state file because the device itself only remembers 12 hours |
| **USB serial devices** | every `/dev/ttyUSB*` probed and classified (MeshCore repeater vs. MeshCom) using OS info + one serial command per port; survives USB port swaps; Serial/MAC column (native-USB ESPs expose the chip MAC) |
| **USB device watchdog** | ONLINE/OFFLINE state machine for every tracked peripheral (serial bridges, storage sticks) driven purely from `/sys` enumeration — catches a stick that silently disappeared, even across reboots |
| **Operating system** | what this machine is and how it sits: distro (os-release), kernel + arch (`uname`), board model (`/proc/device-tree/model`), memory available, load 1/5/15, systemd state incl. failed units (red when degraded), **open updates** counted from the local apt index (cached 30 min in `os-facts.json`, counted stamp + F41 index date on one row) and the last `status installed` line from `dpkg.log` — all local reads, no network (F42) |
| **Package source** | the box has no internet of its own: while it stands at its site it fetches packages through one apt-cacher-ng behind Hamnet. A selector probes the two addresses of that one cache host (home LAN when the box is here, Hamnet address when it is there), writes the apt drop-in and records the choice in `apt-proxy.json`; the page then names the active source, when it was chosen, the configured maintenance window with live countdown to its next slot (the honest answer to "when does apt run next" — F41 decided: manual, never a timer), how old the fetched index is and what each candidate's probe said (F41, window row F42) |
| **Network interfaces** | one row per interface (lo omitted): link state, MAC and every IPv4/IPv6 address with scope labels (global/ULA/link) and dynamic-lease hints; default route tagged, Hamnet referrals as footer line — your "how do I connect here" table |
| **Storage** | every persistent physical disk (`sd*`, `mmcblk*`, `hd*`, NVMe; zram/loop excluded): total size, used, available, %, mount points — df semantics summed per disk |
| **Backup mirror** | the F44 mirror script keeps a bootable copy of the whole box on the second USB stick; the page reads that script's manifest from the source side (no mount, no subprocess) and says when the copy was made and how old it is (**STALE in red** past 8 days — a weekly backup that quietly stopped is the failure mode), what the run proved, its duration per pass, what was copied, the read-only fsck verdicts, every rsync return code, and that an installed-but-never-run script is spelled out in red. File-system IDs from the manifest never reach the page (F47) |
| **Clock & NTP** | device clocks of the repeater (auto-syncs the repeater when it lags) and the MeshCom GPS/RTC unit, plus the Pi's own NTP state and your browser's clock; a per-row button can manually set any clock (Pi or attached device) from the browser via `/settime` |
| **Temperatures** | one row per thermal source (the Pi 3 B+ has exactly one: the SoC) with the current reading and the permanent absolute min/max incl. date+time (UTC) — state survives reboots in `temps-ever.json`, delete it to reset |
| **PiUPS+ / Power** | UPS status bits + five traced electrical readings, parsed from the piupsmonitor daemon's debug log tail — zero extra I²C traffic |
| **Network self-heal** | watchdog for the tracked interface: N minutes without IPv4 escalate through a ladder (`link down/up` → NM connection re-up → …), optionally ending in a reboot as fourth rung; one cron-minute per step, record in `net-heal.json` (F36/F37) |
| **Reboot policy + boot guard** | demand-driven reboots for a pending kernel inside one maintenance window, all health gates green, budgeted — and a boot guard that notices a reboot storm (three boots within 20 min of boot time, measured from `/proc/uptime`, no RTC needed) and locks every automatic reboot behind `rescue.lock` until a human clears it; boot history on the page and, via a oneshot unit, one journal per boot archived on the USB stick (F37/F38/F39) |

All tables are sortable (third click restores device order) and pre-sorted with visible
sort indicators — the nodes table opens sorted by Last seen (freshest first). Timestamps
tick live in the browser. The features carry stable internal
change IDs (F1–F47, F40 unused) which also appear in engine comments and test file
names — decoded in [FEATURES.md](FEATURES.md).

One engine file can serve several boxes (F27): an optional `box-config.json`
next to the script overrides page title, station identity, serial port family
(e.g. `/dev/ttyACM*`) and output dir — see [deploy/README.md](deploy/README.md).
Branding/identity values are deployment-private and live only on each box.

## Layout

```
mesh-neighbors.py        the engine: probe -> state -> HTML (run every minute by cron)
mesh-time-sync.py        tiny loopback HTTP service for manual time sync (/settime)
piups-log-relay.py       tails the RAM debug log, writes a compact forensic copy to a USB stick
tools/                   small helper scripts (meshcli console wrappers, apt update, temps)
deploy/                  systemd units, nginx snippet, crontab, tmpfiles, logrotate, fstab,
                         piupsmonitor.conf, node-name map example, and the bootable-mirror
                         script + units for the second USB stick (F44), plus the udev rule and the
                          target-disk drop-in a desktop box needs to keep the
                          automounter off the mirror stick
web/index.html           the landing page embedding meshbox.html
tests/                   dependency-free test suites (synthetic fixtures, no hardware needed)
requirements.txt         venv top-level pins (meshcore-cli, esptool; engine needs pyserial)
```

## How it works

Every minute cron runs `tools/meshcli-neighbors.sh`, which invokes the engine. The
engine probes **all** `/dev/ttyUSB*` ports under per-port flocks (so an interactive
console on one port never blocks the other), wakes each with a bare CR and classifies:

- answer to `neighbors` → MeshCore repeater. Reply format
  `{pubkey-prefix}:{secs_ago}:{snr*4}`, max 8 entries (see MeshCore firmware,
  `examples/simple_repeater/MyMesh.cpp::formatNeighborsReply`).
- answer to `--info` with a parseable MeshCom block → MeshCom unit.

Plus `clock`/`--pos`/`get name`/`ver` queries, OS-level USB enumeration and a state
machine in `/var/lib/meshcore/*.json` (atomic writes). The rendered page is written to
`/var/www/html/meshbox.html` (public area; the admin area is published next to it as
`meshbox-admin.html` — see F50/F51) and embedded into the landing page.

## Setup (short version)

1. Python venv with `meshcore-cli` (provides `meshcli` + `pyserial`): see `requirements.txt`.
2. Adapt the constants near the top of `mesh-neighbors.py` (node name, frequency,
   paths) and drop a `mesh-node-names.json` next to the engine
   (start from `deploy/mesh-node-names.example.json`). For filling it with
   display names from public data see the name-resolution how-to in
   [`deploy/README.md`](deploy/README.md#name-resolution--privacy).
3. Install the pieces from `deploy/`: cron line, systemd units (time-sync service,
   log relay), nginx `location = /settime` proxy, tmpfiles/logrotate for the UPS log.
4. Make sure the output file exists and is writable by the cron user; the engine
   rewrites it in place each run.

### Note on `/settime`

The emergency clock endpoint is bound to `127.0.0.1:8090` and only reachable through
the nginx proxy; it validates the value (epoch seconds, sane range) but is **not
authenticated** — keep it on a trusted LAN/hamnet segment or add auth yourself.

## Versioning

Since F45 the engine carries a Semantic Versioning number (`MESHBOX_VERSION`):
**minor** increases with every deployed feature and equals that feature's F-number
(F45 → 1.45.0), **patch** with fix-only deployments, **major** is reserved for
breaking changes to the box-config or state-file contracts. The rule is checked,
not remembered: `test-f47` t1 compares the minor against the newest `## F<id> ·`
heading in `FEATURES.md`, so a feature that changes no engine code still moves the
number — F54 (one line in one nginx file) shipped as 1.54.0. Unused numbers stay
as gaps (F40, F52, F53). Every generated page
ends with `meshbox vX.Y.Z · git <commit> · github.com/sho81/meshbox`; the commit
hash is written by the deploy into box-local `/var/lib/meshcore/git-rev.txt` and
read fresh each run — a footer that could lie renders `unknown` instead.

## Tests

The suites in `tests/` run anywhere (pure stdlib, synthetic `/sys` and log fixtures,
no repeater needed; `node` is used for one JS harness). `test-core.py` covers the
foundational behaviors (F1/F4/F7/F8/F11/F12), `test-services.py` the two companion
daemons (F13/F16), the `test-fNN.py` suites their feature plus the earlier ones:

```
python3 tests/test-core.py mesh-neighbors.py
python3 tests/test-services.py mesh-time-sync.py piups-log-relay.py
python3 tests/test-f18.py mesh-neighbors.py
python3 tests/test-f19.py mesh-neighbors.py
python3 tests/test-f21.py mesh-neighbors.py web/index.html
python3 tests/test-f22.py mesh-neighbors.py
python3 tests/test-f23.py mesh-neighbors.py
python3 tests/test-f24.py mesh-neighbors.py mesh-time-sync.py
python3 tests/test-f25.py mesh-neighbors.py
python3 tests/test-f26.py mesh-neighbors.py
python3 tests/test-f27.py mesh-neighbors.py
python3 tests/test-f28.py mesh-neighbors.py
python3 tests/test-f29.py mesh-neighbors.py
python3 tests/test-f30.py mesh-neighbors.py
python3 tests/test-f31.py mesh-neighbors.py
python3 tests/test-f32.py mesh-neighbors.py
python3 tests/test-f33.py mesh-keymap.py
python3 tests/test-f34.py mesh-neighbors.py
python3 tests/test-f35.py mesh-neighbors.py
python3 tests/test-f36.py mesh-neighbors.py
python3 tests/test-f37.py mesh-neighbors.py
python3 tests/test-f38.py mesh-neighbors.py
python3 tests/test-f39.py mesh-neighbors.py
python3 tests/test-f41.py mesh-neighbors.py
python3 tests/test-f42.py mesh-neighbors.py
python3 tests/test-f43.py mesh-neighbors.py
python3 tests/test-f44.py            # the mirror script needs no engine argument
python3 tests/test-f47.py mesh-neighbors.py
python3 tests/test-f45.py mesh-neighbors.py
python3 tests/test-f46.py mesh-neighbors.py
python3 tests/test-f49.py mesh-neighbors.py
python3 tests/test-f50.py mesh-neighbors.py
```

All suites run on every push via GitHub Actions (`.github/workflows/test.yml`).
Which means the tree worth measuring is the tree that gets committed: run the
whole set **after** the last edit, not a subset after a temporary revert. On
2026-12-11 CI was the one that noticed a feature heading in `FEATURES.md` without
the version bump it requires (`test-f47` t1, see Versioning above) — locally that
had looked green, because three suites had run against a tree that no longer
existed.

## License

MIT — see [LICENSE](LICENSE). Protocol behaviour documented after the MeshCore
firmware (MIT, meshcore-dev). This project is unaffiliated; DK0MAV is a licensed
amateur station call sign.
