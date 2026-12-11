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
   `nginx-sites-enabled-default.conf` (nginx, public page on :80) and
   `lighttpd-mesh-dashboard.conf` (lighttpd: alias for the public page).
   Since F50 neither file proxies a write endpoint — see the admin section below.
4. Optional: `mesh-time-sync.service` + the **mTLS admin listener** (F50,
   `nginx-mesh-admin.conf`) enable the browser-driven "set this clock" buttons
   (loopback service on 8090, reached only through :8443).
5. The embedding `index.html` is per-box (title/header/ASCII art = branding).
   The ASCII art block is optional — omit the `<pre>` block when there is none.

Identity/branding strings (callsigns, station names, QRGs) stay on the box;
this repo only carries the mechanism and these placeholders.

## Updating the engine on a running box

Measured on both boxes on 2026-12-11. **The engine is not a service.** It is the
one cron line from the checklist, and it does not run as the same user on both
boxes: root's crontab runs `python3 /usr/local/bin/mesh-neighbors.py` directly,
the other box runs it as the unprivileged box user through `meshcli-neighbors.sh`
with a venv interpreter. There is no unit to restart — the next cron minute
executes the file that is installed now, so the window that matters is the moment
the file is half-written, not a service outage. And leave the generated page
alone: the engine rewrites both areas in the same run.

1. Copy the new engine to `/tmp` and check it with **the interpreter that will
   run it**:
   `"$PY" -c 'import py_compile; py_compile.compile("/tmp/engine-new.py", doraise=True)'`
   — venv python on one box, `/usr/bin/python3` on the other.
2. Then, in **one** privileged run: timestamped backup
   (`cp -a /usr/local/bin/mesh-neighbors.py /root/engine-backups/mesh-neighbors.py.<ts>`,
   prune with an explicit list, never `cp -a -t`), `install -m 755 -o root -g
   root /tmp/engine-new.py /usr/local/bin/mesh-neighbors.py`, write
   `git rev-parse HEAD` into `/var/lib/meshcore/git-rev.txt`, remove the `/tmp`
   copy. `git-rev.txt` is owned differently on the two boxes (root vs. the box
   user) — redirecting into an existing file keeps its owner and mode.
3. Wait for the next cron minute and **measure** rather than assume: page footer
   shows the new version, the engine log gains one `ok:` line per minute,
   `md5sum /usr/local/bin/mesh-neighbors.py` equals the repo artifact, and
   `tools/f50-drill.sh` still reports 16 ok per box.

Rollback is the same path in the other direction: install the backup, and the next
minute runs the old engine.

## Public page vs. admin area (F50)

One engine run publishes **two page areas**: the public page (`meshbox.html`,
served on :80, may be read from Hamnet) and the admin page
(`meshbox-admin.html`, the sibling in the same directory). Write controls are
wrapped in `admin_only()` and therefore exist only in the admin variant; the
four write endpoints are served **only** on the mTLS listener :8443. On :80 a
POST to `/settime`, `/keymap-update`, `/wlan-scan` or `/apt-probe` answers 404 —
from the LAN exactly as from Hamnet. That is deliberate: one certificate-free
side door makes the certificate optional.

Artifacts (install on **both** boxes, same files):

| File | Installs as | Purpose |
| --- | --- | --- |
| `nginx-mesh-admin.conf` | `/etc/nginx/sites-available/meshbox-admin` + symlink into `sites-enabled/` | the :8443 server: client certificate mandatory, our CA, CRL, `X-Admin-DN` to the backend |
| `nginx-mesh-admin-http.conf` | `/etc/nginx/conf.d/meshbox-admin.conf` | `log_format meshadmin` + `limit_conn_zone` (not allowed inside `server{}`) |
| `nginx-sites-enabled-default.conf` | the box's default site | public :80 server — **no** write route any more |
| `lighttpd-mesh-dashboard.conf` | `/etc/lighttpd/conf-available/95-mesh-dashboard.conf` | public page alias on lighttpd boxes — **no** write route any more |
| `meshbox-pki.sh` | run on the operator workstation (never on a box) | CA, box certificate, client certificates, revocation, CRL |

Order for a new box: `meshbox-pki.sh server <box-name> IP:<addr> [IP:<addr2> DNS:<name>.local]` →
`meshbox-pki.sh deploy-server <ssh-host> <ssh-user> <box-name>` (installs
`/etc/meshbox/pki/{ca.crt,ca.crl,box.crt,box.key}`, key `root:www-data 640`) →
install the two nginx files → `nginx -t && systemctl reload nginx` →
`meshbox-pki.sh client "<CN>" ["<CN2>" ...]` for the admin devices in one run and import the
PKCS#12 files (passwords are asked interactively, one per device; they never go into a
file or a commit).

The SAN list matters: OpenSSL 3 (both boxes) verifies a server certificate by
**subjectAltName**, a CN alone is refused — so pass every address the box is
actually reached by (LAN, Hamnet forward, mDNS name, and `IP:127.0.0.1` for the
drill's loopback check). Those addresses stay in the local PKI directory, never
in this repo (`tests/test-f50.py` t48 checks the artifacts).

Password discipline is enforced by the tool, not by good intentions: every password
is typed twice, at least 8 characters, and a password that was already used in the
same run — including the CA passphrase, which is the value people re-type by habit —
is refused **before** any key or CSR is generated. Box keys carry no password: nginx
has to read them on reload, so they are protected by ownership (`root:www-data 640`)
and by ssh as the transport, not by a passphrase the master process could not answer.

**Why nginx on a lighttpd box too:** measured 2026-12-08 — lighttpd 1.4.69 does
client certificates *and* CRLs correctly, but it cannot pass the verified client
DN to the backend, so the write audit would lose *who* acted. nginx hands over
`$ssl_client_s_dn`. Both nginx versions on our boxes speak ECDSA P-256.

Pitfalls, both measured:

* **Port :8443 collides with an example** — `89-skyaware.conf` (second box) ships
  a commented HTTPS block for :8443. Enabling it makes lighttpd bind the admin
  port. Keep the comment as a warning in both web artifacts.
* **Backups must stay out of `sites-enabled/`** — it is included with a wildcard;
  a `meshbox-admin.bak-…` becomes a second server block and nginx refuses to
  start (same trap as the default site's `default_server`). Check config and
  reload in **one** command (`nginx -t && systemctl reload nginx`, likewise
  `lighttpd -tt -f /etc/lighttpd/lighttpd.conf && systemctl reload lighttpd`) —
  never chained with `;`, or a broken config is reloaded anyway.
* **Admin page readability** — the engine writes the admin variant with the mode
  of the existing target (644 on a fresh install); after the first F50 run check
  that the web-server user can read it, and never put it under `/root` (lighttpd
  answers 403 there even with a valid certificate).

Revocation: `meshbox-pki.sh revoke <serial|crt>` re-issues `ca.crl`; copy it to
both boxes and reload. That is the whole emergency path (target < 5 min). A CA
swap is only needed if the CA itself is compromised. Leaf certificates live 395
days — rotate before they expire. The NAS copy of `PKI_DIR` is the whole recovery
set: CA key (openssl stores it encrypted), `index.txt`/`serial`/`crlnumber` + CRL,
every certificate, and the PKCS#12 files — which already are the client keys,
sealed with their device passwords. The leaf keys of the **boxes** are deliberately
not archived anywhere: `server <box> <SAN...>` + `deploy-server` re-creates them in
a few minutes and needs no secret, so an encrypted archive of our own would only
add a fourth passphrase and a lockout failure mode. ARRL/LoTW certificates are not accepted as a
client credential (RSA-1024 vs. Security level 2 on both boxes, and a worldwide
root would make every ARRL member an admin).

Key material, CA, CRL and the PKI directory belong on the workstation and in the
NAS backup — **never in this repo**; `tests/test-f50.py` scans the tree for
certificate/key blocks and for device addresses in the F50 artifacts.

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
| `meshbox-apt-probe.py` | box:`/usr/local/bin/` | F48 loopback service (port 8091) behind `POST /apt-probe`: runs only the selector's dry `--json`, single-flight + 60 s cooldown, sidecar `/run/meshbox/apt-probe-manual.json` |
| `meshbox-apt-probe.service` | box:`/etc/systemd/system/` | F48 unit: non-root (DynamicUser), private /run/meshbox, ProtectSystem=strict — the endpoint that probes may not be able to do anything else |
| `meshbox-wifi-set.sh` | box:`/usr/local/bin/` | F49 SSH-only helper: connect a MeshCom chip to a WLAN (blind password prompt or `--from-nm` from the NM keyfile — never an argument); inside the port flock: setssid/setpwd/save, verify via wifistat |

Since F42 the page shows this block directly under the `Operating system` block, and the
block carries a `Maintenance window` row: the configured slot (same one the reboot
policy uses) with a live countdown, or "open now" — the manual window is the only
"next apt contact" there is.

The addresses in `apt-proxy.conf.example` are RFC 5737 examples — this repo is public, so the
real LAN and Hamnet addresses go on the box (and in the plan), never into git. The same rule
covers names: the dashboard learns which machine hides behind an address from
`"apt_source_names"` in `box-config.json`, and the selector takes it from
`MESHBOX_APT_CACHE_HOST`.

**F48 — full probe + manual button (on a box that has the candidate file):**

```bash
sudo install -m 0755 meshbox-apt-probe.py /usr/local/bin/
sudo install -m 0644 meshbox-apt-probe.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now meshbox-apt-probe
# and the proxy route: the nginx example carries `location = /apt-probe`
# (port 8091, proxy_read_timeout 15s); the lighttpd example carries the
# equivalent block commented out — enable it only on boxes with candidates.
```

Since F48 every selector run probes **all** candidates (no short-circuit) and records
latency + error class per candidate (`apt-proxy.json` schema 2, `probed_utc`). The
button endpoint runs the same probes in the dry `--json` mode as a non-root service:
it can answer "is the radio path alive" but cannot write the drop-in, run apt, or
touch the selection book — the window run stays the only thing that changes apt. The
page renders the sidecar (`/run/meshbox/apt-probe-manual.json`) as its own "Manual
probe" line; boxes without `/etc/meshbox/apt-proxy.conf` show no button at all.

**F49 — radio chips + WLAN scan (engine already does the chip part; only the scan route and
the SSH helper need installing):**

```bash
sudo install -m 0755 meshbox-wifi-set.sh /usr/local/bin/
# the /wlan-scan route goes to the EXISTING mesh-time-sync.service on 8090 —
# nginx example carries `location = /wlan-scan`; the lighttpd example folds it
# into the existing (settime|keymap-update|wlan-scan) regex.
```

Since F49 the page shows one row per radio chip (MeshCom via `--wifistat` each minute —
read-only; repeaters marked "kein WLAN (Repeater-FW)") and, where a WLAN interface works,
a "Scan WLANs" button that only queues a marker: the engine takes the SSID snapshot in its
next run. Connecting a chip to a network is a deliberate SSH action (`meshbox-wifi-set.sh`)
— the browser path has no way toward the radio, and the password never becomes an argument.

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

## Bootable mirror on the second USB stick (F44)

The box keeps a **partition-accurate, bootable copy of itself** on the second USB
stick that sits in the same machine, so a dead SD card means „card out, stick in,
power cycle" instead of a rebuild by hand. Plan: `DK0MAV-Vollspiegel-Backup-Plan-F44.md`
(NAS). This is the only artifact in the repo that writes to a disk in a running box.

| File in this folder | Goes to | Purpose |
| --- | --- | --- |
| `meshbox-mirror.sh` | box:`/usr/local/bin/` | `--check` / `--init --yes` / `--sync` / `--fixup` / `--verify` / `--selftest` |
| `meshbox-mirror.service` | box:`/etc/systemd/system/` | one-shot unit: `TimeoutStartSec=6h`, `Nice=10`, `IOSchedulingClass=best-effort` + `IOSchedulingPriority=7`, `ConditionPathExists=!/var/lib/meshcore/rescue.lock`, log `append:/var/log/meshbox-mirror.log` |
| `meshbox-mirror.timer` | box:`/etc/systemd/system/` | `Sun *-*-* 06:15:00 UTC` + `RandomizedDelaySec=1800`, `Persistent=true` — **enabled where a target stick exists**, disabled (installed only) where none is plugged in |

Nothing here needs installing a package: `rsync`, `e2fsprogs`, `dosfstools`,
`util-linux` are on the box already. One trap when checking that by hand: a normal
SSH session's `PATH` does **not** contain `/usr/sbin`, so `blkid`, `mkfs.ext4`,
`e2fsck`, `sfdisk` look „missing" unless the full path is used — the script calls
every one of them by absolute path.

```bash
meshbox-mirror.sh --check            # gates + identity facts, writes nothing
meshbox-mirror.sh --init --yes       # DESTROYS the stick: fresh fs IDs, table untouched
meshbox-mirror.sh --sync             # the mirror run (two rsync passes per filesystem)
meshbox-mirror.sh --fixup            # rewrite the target's cmdline.txt + fstab
meshbox-mirror.sh --verify           # prove the target's boot chain
```

`--fixup` and `--verify` mount the stick themselves and unmount it again afterwards:
unmounted is the state the stick normally lives in, and „is this mirror bootable?" is
the question an emergency asks in exactly that state.

Two facts that decide the design, both measured on the box:

* **Never let source and target share an ext4 UUID or a FAT volume ID.** The old
  card-copy on this stick carried both of the running card's IDs, and
  `/dev/disk/by-uuid/<root uuid>` resolved to the **stick**. `--init` heals that
  (`mkfs` with fresh IDs, labels `MIRRORBOOT` / `rootfs-mirror`); `--sync` refuses
  to run while they collide again. `blkid` reports a vfat volume ID as `UUID` —
  `-s SERIAL` is empty on these sticks, which is what a first version of the gate
  got wrong.
* **The target's own boot files must name the target.** `cmdline.txt` uses
  `root=PARTUUID=<disk signature>-02` and `fstab` uses the same two PARTUUIDs, so
  every run rewrites both files inside the mirror from `blkid` output, with a
  read-back check. `--fixup` and `--verify` do exactly those two steps on their
  own — which also works with the stick in another machine.

The mirror gets **no fstab entry** and stays unmounted by default: a sick stick must
not slow down or hang the box's own boot. The manifest stays on the source at
`/var/lib/meshcore/mirror-latest.json` so the engine can read it without mounting
anything. Cost, measured: the stick writes at 2.2 MB/s on USB 2.0 (`dd`,
`conv=fdatasync`), and the first real `--sync` moved data at 0.6–0.8 MB/s effective
(rsync metadata over 176k entries on a live box) — the first full run measured
**9876 s ≈ 2.7 h**, an incremental run **170–282 s**, because even a nearly empty pass
has to stat that many files twice. That is why the unit is bounded
(`TimeoutStartSec=6h`) and deprioritised (`Nice=10`, IO best-effort/7).

The suite (`tests/test-f44.py`, 67 checks) drives this real script
against temp trees; the gate for „the live root is on the target disk" is the one
that must never be relaxed, not even for `--init`.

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
