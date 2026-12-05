# deploy/ — wiring files & multi-box operation

One engine file (`mesh-neighbors.py`) serves any number of boxes. Every box
is just an instance: the first box needs no extra files at all (its values
are the engine defaults), each further box is created **by config only** —
no fork, no per-box directory in this repo. Everything box-specific lives in
files **next to the script on the box**, none of it in git:

| File (on the box, next to the engine) | Purpose |
| --- | --- |
| `box-config.json` | page title, station header, the four identity strings, serial family (`ports_glob`), output dir, SNR-stairs scale (`bar_min`/`bar_max`, defaults −20/+8 dB), optional `node_link_url` (F31 map-link template, `""` = links off), and optional `node_names` (key prefix -> display name, merged over the name file below). See `box-config.example.json` — every key optional, absent = engine defaults |
| `mesh-node-names.json` | node id -> display name map (shape: `mesh-node-names.example.json`); optional when all names live in `box-config.json` |
| `mesh-keymap.py` | F31 companion: streams the public map.meshcore.io node list (~19 MB gzipped) and writes `mesh-keys.json` (prefix -> full public key, basis for the name deep-links) + `keymap-status.json` (the "Last node lookup" label) into the state dir. Run manually or via the dashboard button (service route `POST /keymap-update`, single-flight + 15 min cooldown) — see `mesh-keys.example.json` for the output shape |

## Checklist for a new box

1. Install `mesh-neighbors.py` + `box-config.json` + `mesh-node-names.json`
   in `/usr/local/bin/`, cron one line (system python3 is enough when
   pyserial is packaged):
   `* * * * * /usr/bin/python3 /usr/local/bin/mesh-neighbors.py >>/var/log/mesh-neighbors.log 2>&1`
2. CDC-ACM adapters (ESP32/CH340 boards): set `"ports_glob": "/dev/ttyACM*"` —
   the USB tables/watchdog and the F24 time-sync targets follow automatically.
3. Serve the page from its own dir (`"www_dir"`, e.g. `/var/www/mesh`) so an
   existing web app keeps the document root. Web examples in this folder:
   `nginx-sites-enabled-default.conf` (nginx) and
   `lighttpd-mesh-dashboard.conf` (lighttpd: alias + `/settime` proxy,
   needs `lighty-enable-mod proxy`).
4. Optional: `mesh-time-sync.service` + the `/settime` proxy enable the
   browser-driven "set this clock" buttons (loopback service on 8090).
5. The embedding `index.html` is per-box (title/header/ASCII art = branding).
   The ASCII art block is optional — omit the `<pre>` block when there is none.

Identity/branding strings (callsigns, station names, QRGs) stay on the box;
this repo only carries the mechanism and these placeholders.

## Package source over Hamnet (F41)

The box has no internet of its own. While it stands at its site it gets its packages from
**one** apt-cacher-ng on the cache host, reached either over the home LAN or through the Hamnet —
plain `http`, no TLS, because nothing may be encrypted on the Hamnet path and apt's signed
`InRelease` already carries the integrity. Plan: `DK0MAV-Apt-Cache-Hamnet-Plan-F41.md`.

| File in this folder | Goes to | Purpose |
| --- | --- | --- |
| `apt-cacher-ng-meshbox.conf` | `<cache host>:/etc/apt-cacher-ng/local.conf` | the cache itself: `ForceManaged: 1`, the three repositories the box uses, rate cap, age/keep, no CONNECT tunnel |
| `nft-meshbox-aptcache.nft` | `<cache host>:/etc/nftables.conf` (or a boot script) | source ACL (Hamnet prefixes + home LAN, never `44/8`), connection rate limit, MSS clamp — the three things airOS cannot do |
| `apt-proxy.conf.example` | box:`/etc/meshbox/apt-proxy.conf` | the two candidates, order = priority |
| `meshbox-apt-proxy-select.sh` | box:`/usr/local/bin/` | probes the list, writes the apt drop-in, records `apt-proxy.json` for the page |
| `apt.conf.d-99-meshbox-hamcache` | box:`/etc/apt/apt.conf.d/` | starting point the selector overwrites; safe default (no proxy), archives on the USB stick |

Since F42 the page shows this block directly under the `Operating system` block, and the
block carries a `Maintenance window` row: the configured slot (same one the reboot
policy uses) with a live countdown, or "open now" — the manual window is the only
"next apt contact" there is.

The addresses in `apt-proxy.conf.example` are RFC 5737 examples — this repo is public, so the
real LAN and Hamnet addresses go on the box (and in the plan), never into git. The same rule
covers names: the dashboard learns which machine hides behind an address from
`"apt_source_names"` in `box-config.json`, and the selector takes it from
`MESHBOX_APT_CACHE_HOST`.

**Cache host (the machine that runs apt-cacher-ng, once):**

```bash
sudo apt-get install -y apt-cacher-ng                    # Debian: 3.7.x
sudo install -m 0644 apt-cacher-ng-meshbox.conf /etc/apt-cacher-ng/local.conf
# the stock file MUST go: its ~12 Remap- lines merge with ours, a drop-in cannot close them
sudo mv /etc/apt-cacher-ng/acng.conf /etc/apt-cacher-ng/acng.conf.dpkg-dist
sudo install -m 0644 nft-meshbox-aptcache.nft /etc/nftables.conf
sudo nft -c -f /etc/nftables.conf && sudo systemctl enable --now nftables
# Applying the file twice is safe on purpose: `nft -f` ADDS objects, so a file
# without a self-reset leaves a second copy of every rule behind (measured:
# install + `systemctl restart nftables` doubled them, and a second `limit rate`
# bucket lets about twice the intended Hamnet traffic through). The file starts
# with `table inet meshbox_aptcache { }` + `delete table inet meshbox_aptcache`
# so it replaces itself; check with `nft -a list chain inet meshbox_aptcache guard`.
# No `flush ruleset` anywhere: that would also delete a firewall somebody else
# owns on this host.
sudo systemctl restart apt-cacher-ng
```

Check what the daemon really read (an empty value in a config file can mean "unset"). One
variable per call — `acngtool printvar A B C` prints the first value and then a usage error:

```bash
for v in ForceManaged PassThroughPattern MaxDlSpeed ExThreshold KeepExtraVersions CacheDir; do
  printf "%-18s %s\n" "$v" "$(sudo /usr/lib/apt-cacher-ng/acngtool printvar $v | head -1)"
done
df -m /var/cache/apt-cacher-ng                             # feed this to --cache-disk below
```

Then prove the two properties the design depends on, with curl through the proxy: the three
repositories of the box answer `200`, a foreign host and the archive root answer **403**, and a
CONNECT attempt (`curl -p -x http://127.0.0.1:3142 https://deb.debian.org/`) dies without a
tunnel. Read the nft counters after a window run: `nft list table inet meshbox_aptcache` — the
`counter drop` line staying at zero means the ACL never had to refuse anybody.

Verified on the host 2026-12-05: `AdminAuth` is set in `/etc/apt-cacher-ng/security.conf`
(0640 root:apt-cacher-ng, password never in this repo); the read-only info page still answers
`200` without credentials, which is what upstream does.

Set `AdminAuth` in `/etc/apt-cacher-ng/security.conf` before anyone opens
`http://<host>:3142/acng-report.html`: the admin buttons on that page are unauthenticated as
shipped. Keep the password out of git, like every other secret here.

**Maintenance window (on the box, as root — never a timer):**

```bash
/usr/local/bin/meshbox-apt-proxy-select.sh            # picks the reachable candidate, rc 1 = nobody home
apt-get update
/usr/local/bin/meshbox-apt-proxy-select.sh --note-index    # records how fresh the index is
apt-get -s upgrade | head                              # look before installing
```

The cache's own disk is not visible from the box, so the number is read where it lives and
typed in — on the cache host: `df -m /var/cache/apt-cacher-ng`, then on the box
`meshbox-apt-proxy-select.sh --cache-disk 42000`. It only feeds the dashboard row; nothing
acts on it automatically, which is why `ExThreshold`/`KeepExtraVersions` do the real work.

A pending kernel is then handled by the F37 policy, not here. Nothing in F41 reboots
anything, and nothing in it may add a route or an interface to the box — the box stays an
endpoint (the F41 suite fails the build if such a line appears).

### Pulling packages down that lane

The cache makes an upgrade affordable, it does not make it automatic: `apt-daily*`
timers are masked on the box, the maintenance window is the only trigger. Two things
this run (2026-12-05, 139 packages) taught:

* **Kernel metapackages are invisible to `apt list --upgradable`.** Moving
  `linux-image-rpi-v8` from one kernel to the next installs *new* packages, so the
  plain `upgrade` solver holds it back and the metapackage never appears in the list.
  Ask `apt-cache policy linux-image-rpi-v8` instead, and let the pending kernel be the
  thing the reboot policy acts on — installing a kernel does not reboot by itself.
* **Judge the run by `dpkg -C` and `nginx -t`, not by the download log.** The only
  failure was self-inflicted: a config backup sitting in `sites-enabled/`, which nginx
  includes with a wildcard (see the PITFALL note in `nginx-sites-enabled-default.conf`).
  `nginx -t` failed on a duplicate `default_server`, the nginx package stayed
  half-configured (`dpkg -l` showed `iF`), and the page stopped answering while the
  fetching phase had looked perfectly healthy. Keep backups in
  `/root/nginx-conf-backups/`, outside every include glob.

## Name resolution + privacy

The nodes table shows a display name per node — the **first 8 hex digits of
the node's public key** are the lookup key. Two box-local sources, both
optional, merged at render time (F29: box-config wins):

1. `mesh-node-names.json` next to the engine — a flat JSON object,
   `{ "<KEY8>": "<Display Name>" }` (shape: `mesh-node-names.example.json`)
2. `node_names` object inside `box-config.json` — same shape, overrides
   entries of the file

Where names come from: the official MeshCore internet map publishes every
uploaded node advert. Browsing: <https://map.meshcore.io/> (search accepts a
key prefix; the node popup shows name + full key). Machine readable:

```
GET https://map.meshcore.io/api/v1/nodes
```

A JSON array (~75k entries); relevant fields: `public_key` (hex string —
prefix-match the first 8 digits, case-insensitive), `adv_name` (advertised
name), `type` (0 client, 1 repeater, 2 room server, 3 sensor). Example —
resolve a handful of prefixes seen in your dashboard:

```bash
curl -s https://map.meshcore.io/api/v1/nodes | python3 - <<'PY'
import json, sys
want = {"AABBCCDD", "11223344"}          # your key prefixes, upper case
for n in json.load(sys.stdin):
    if n["public_key"][:8].upper() in want:
        print(n["public_key"][:8].upper(), "->", repr(n.get("adv_name")))
PY
```

Caveats: advertised names may contain emoji; nodes can rename or re-key
(same site, new prefix); plenty of private nodes are never uploaded, so
their names stay your own manual entries.

**Privacy rule: a filled-in name map is personal data** (callsigns, site
names). It lives on the box only — never commit it; this repo ships nothing
but placeholder examples.
