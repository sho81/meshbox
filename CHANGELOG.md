# Changelog

Deploy log by date. Feature-by-feature documentation lives in
[FEATURES.md](FEATURES.md); the F-numbers there are the same IDs you find in
engine comments and test file names.

## 2026-12-11

- **A correction first: the 2026-12-09 explanation for the Firefox failure is not a
  measurement.** That entry claims NSS "does not build a chain whose certificate signature
  algorithm it has disabled", based on `certutil -V`. Control experiment with the same library
  (NSS 3.135): an **Ed25519** chain reports `certificate is valid` — and so does a leaf with a
  **deliberately corrupted signature**, and one whose signature is checked against the **wrong
  CA key**. `certutil -V` verifies no signature in that setup, so it proved nothing in either
  direction. What measurement does support: the browser outcome (Ed25519 chain refused, RSA
  chain accepted), leaves with **0 SKI/AKI extensions** (chain built by subject name) and a
  same-named stale CA from the previous generation in the browser store. The two fixes stand:
  `authorityKeyIdentifier = keyid:always,issuer` on every leaf (`78d2a05`, chain built by
  **key**) and the RSA-3072 CA. `FEATURES.md` now says this where the claim was written.
- **The admin area works in the browser now, and the store check became a tool.** Measured in
  the NSS store by **fingerprint** (never by nickname — both CA generations are named
  "meshbox admin CA"): the active profile holds exactly our new CA (trust `C,,`) plus the
  client certificate, and no trace of the old generation. `origin/main` moved to `78d2a05`;
  GitHub reports both pending commits `verified=true`.
- **F54 is new: the admin listener answers TLS 1.3 and nothing older.** Measured before the
  change: `:8443` accepted **TLS 1.2** on both boxes, while TLS 1.0/1.1 were already refused by
  this vHost — proven only by probing the second box with **its own** OpenSSL 3.0 (a modern
  workstation OpenSSL refuses to *send* old versions), which answers
  `tlsv1 alert protocol version` (alert 70) and thereby shows that the distro `nginx.conf`
  (still `TLSv1 TLSv1.1 TLSv1.2 TLSv1.3` on that box) does not reach `:8443`. The artifact now
  reads `ssl_protocols TLSv1.3;`; the distro files are untouched, no `ssl_ciphersuites` pin and
  no HSTS (this area is reached by address, not by domain). The drill grew section **F**
  (forced `-tls1_2` must produce no TLSv1.2 session, forced `-tls1_3` must produce one whose
  chain verifies against our CA — no client certificate needed, nginx asks for it after the
  handshake), `test-f50` grew **t57/t58** (**58 → 60 checks**, t58 also requiring that the drill
  measures the wire instead of quoting the config). Deploy on both boxes follows this commit:
  backup to `/root/nginx-conf-backups/`, then `nginx -t && systemctl reload nginx` in **one**
  command; the drill then has **16** checks per box. The engine's code is untouched, its version is
  not: the F45 policy is `minor == F-number of the newest documented feature` and `test-f47` t1
  enforces it from FEATURES.md, so F54 ships as **1.54.0** (52/53 remain unused gaps).

- **F54 is live on both boxes, and the deploy exposed a drift.** Measured after the reload, with
  the second box's own OpenSSL: `tls1`, `tls1_1` **and** `tls1_2` answer `tlsv1 alert protocol
  version` (alert 70), `tls1_3` negotiates. From the workstation: no session at all for `-tls1_2`
  on either box, a chain that verifies for `-tls1_3`. Drill section F gives **16/16 per box**
  (run without `--write`, so the audit path E is still unproven). The finding: the admin vHost on
  the second box was **never** byte-identical to the artifact - it read `root /var/www/mesh;`,
  because that box publishes its pages under its own `www_dir` (F27). Copying the artifact
  verbatim there answers **404** in the admin area, and only drill check C notices. The artifact
  now names that single box-specific line, and the procedure is: build the variant, `diff` it
  against the live file (only the intended change may appear), then install with a backup to
  `/root/nginx-conf-backups/`.

## 2026-12-09

- F51 is new: **the two areas get their names, link each other, and the doc root
  leads to the dashboard.** `neighbors.html` was the name of the first table, not
  of the page: the public area is **`meshbox.html`**, the admin area
  **`meshbox-admin.html`**, both as `PUBLIC_PAGE_NAME`/`ADMIN_PAGE_NAME` in the
  engine so the `www_dir` overlay, `admin_out_path()` and every serving artifact
  (nginx, lighttpd, drill, suites) are checked against the same constants. No
  compat redirect — the files were one day old. `http://<box>/` and
  `http://<box>/mesh/` answer **302** to the public page; the hand-written
  `index.html` stays reachable under its own name and its iframe follows. Each
  area badges itself (**public area** / **admin area**) and links to its sibling;
  the public page's admin href is built **in the browser** from
  `location.hostname` (`AREA_JS`), because the box cannot know whether the
  visitor typed a LAN or a Hamnet address, and the admin back link only works
  because the :8443 vHost serves `/meshbox.html` itself. `<title>` is box title +
  area, so two tabs are distinguishable. Suite `test-f50` gains t53–t55 and
  t24b/t24c and builds its deny-rule assertions from the page-name constants
  (**57 checks**); the drill measures the doc root and now requires **302**;
  `MESHBOX_VERSION` → **1.51.0**.
- Two pitfalls found by measurement on the lighttpd box, both now pinned by t54:
  `url.redirect` does nothing without `server.modules += ( "mod_redirect" )` in
  the same file — mod_redirect is **statically compiled**, so `lighttpd -M` does
  not list it (`strings /usr/sbin/lighttpd | grep url.redirect` does) — and the
  redirect status is **301 by default**, while the documented old-style pseudo
  key `temporary => enabled` is accepted **silently and ignored** (`-tt` stays
  green): the real switch is `url.redirect-code = 302`. Second: running the
  engine as root dies on `PermissionError: /var/lock/meshcore-tty*.lock` (the
  locks belong to the box user), so publishing stays the cron user's job and a
  deploy removes old page names only **after** the first cron run with the new
  ones.
- PKI finding, same day, now applied: the 2026-12-08 CA signed with **Ed25519**, and
  Firefox refuses the chain — `SEC_ERROR_CERT_SIGNATURE_ALGORITHM_DISABLED` —
  while nginx serves it complete and `openssl s_client -CAfile ca.crt` says
  **`Verify return code: 0`**. It is not an untrusted issuer (that would be
  `SEC_ERROR_UNKNOWN_ISSUER`): NSS does not build a chain whose **certificate
  signature algorithm** it has disabled. A CA the admin browser cannot verify is
  unusable, so the workshop now builds the CA as **RSA 3072 / SHA-256** while the
  leaves stay **ECDSA P-256**, and the digests go `sha512` → `sha256`. Rehearsed
  in a throwaway `PKI_DIR`: CA `sha256WithRSAEncryption`, leaf `id-ecPublicKey`,
  `openssl verify` OK, PKCS#12 with both certificates. The ceremony ran the same
  evening (**23:16**): new CA (RSA 3072, until 2037), leaves **1000–1003** re-issued
  (ECDSA P-256 public key under an RSA-signed certificate, valid to 2028-01-08), CRL
  re-issued, speaking-name symlinks rebuilt, `openssl verify -crl_check` **OK** for all
  four. Both boxes received the new material at **23:51** — same paths, same modes as
  `deploy-server` (key `root:www-data 640`), old material backed up to
  `/root/pki-backups/<timestamp>/` first, `nginx -t` before every reload, `/tmp` copies
  removed in the same run — and both answer `Verify return code: 0 (ok)` on :8443 with
  **14/14** in the drill using the new client certificate. Still open on the device side:
  import the new PKCS#12 on both admin devices and drop the old CA certificate from
  browser trust. SAN arguments need an `IP:` prefix.

## 2026-12-08

- F50 is new: **public read on :80, every write behind an mTLS admin listener on
  :8443.** The page had one server and one page, so "readable from Hamnet" and
  "can set the system clock" were the same question — four write controls (F24
  `/settime`, F31 `/keymap-update`, F49 `/wlan-scan`, F48 `/apt-probe`) hung on
  the public half. Now one render publishes two areas (`admin_only()` markers,
  `split_admin_areas()`, `publish_page()` per file, sibling
  `neighbors-admin.html` via `admin_out_path()`, `<body data-area=…>` + admin
  badge, `PAGE_MODE` knob). The four routes are **gone** from the public
  artifacts — POST answers 404 from the LAN exactly as from Hamnet, because a
  route that is "protected twice, once free" makes the certificate optional; the
  loopback services (8090/8091) keep their self-tests and cron markers.
  Admin side: `deploy/nginx-mesh-admin.conf` on **both** boxes (nginx on the
  second box as well, because the lighttpd spike proved 1.4.69 does client certs
  + CRL but cannot pass the client DN to the backend), `ssl_verify_client on` +
  own CA +
  `ssl_crl`, `X-Admin-DN`/`X-Admin-Serial` to the backend, `limit_conn`; both
  write services log `admin="CN=…" serial=…` (`admin=local` for loopback).
  `deploy/meshbox-pki.sh`: offline Ed25519 CA, 395-day leaves, box certs (SAN =
  every address the box is reached by), per-device client certs + PKCS#12,
  revoke-by-serial → CRL (emergency < 5 min,
  no CA swap), no secret ever in argv, a password that repeats another one in the
  same run is refused **before** a key exists, and no key/certificate material in
  the repo. ARRL/LoTW certs stay refused (RSA-1024 vs. Security level 2, worldwide
  root). Suite `tests/test-f50.py` (52 checks, incl. the admin artifact refused by
  name on every public listener, and a **stdlib mTLS
  reproduction** — no cert ⇒ refused, foreign CA ⇒ refused, ours ⇒ served — and
  the PKI chain through revocation); `test-f22` follows `publish_page()`,
  `test-f49` t14 `>= 49`; `MESHBOX_VERSION` → **1.50.0**.
  Deploying on both boxes (2026-12-08) taught two rules that `test-f50` t51 pins:
  lighttpd 1.4.69 keeps a **doubled backslash** in a config string as a literal
  backslash, so `"...neighbors-admin\\.html$"` never matched and the decoy admin
  page was served from :80 with 200 — one backslash answers 403; and nginx with
  `ssl_verify_client on` answers **400** ("No required SSL certificate was sent"),
  because TLSv1.3 asks for the client certificate after the handshake — so "no
  connection at all" was the wrong thing for the drill to expect.
- F49 is new: **Radio devices (ESP32) on the page — plus an on-demand WLAN scan
  and an SSH-only connect helper.** The engine now asks every MeshCom port
  `--wifistat` (read-only, inside the flock window; 4.40a's three `;`-lines are
  parsed per key, the misaligned detail line included) and renders a section
  `Station · USB · Rolle · WLAN · SSID · IPv4 · RSSI` right after Network
  interfaces: up green, **down red** ("last disconnect … ago" from uptime −
  `last_disc_ms`), no answer = `unknown`, and MeshCore repeaters show `— kein
  WLAN (Repeater-FW)` instead of a hole. SSID list at a site: button → `POST
  /wlan-scan` → the 8090 loopback service queues a one-shot marker (F24 pattern,
  60 s cooldown, pending marker answers "already queued") → engine runs
  `nmcli dev wifi list --rescan yes` next minute (SIGNAL is NM quality %, not
  dBm; BSSes deduped to strongest) → `wlan-scan.json` + age on the page. A box
  without a working WLAN interface renders the honest line and no button.
  **Connecting a chip stays SSH-only** (`deploy/meshbox-wifi-set.sh`: blind
  `read -rs` or `--from-nm` PSK, never an argument, stdin-only to the serial
  core, `--setssid/--setpwd/--save` inside the flock, journal free of secrets);
  the browser path cannot touch a radio — t11 greps engine/service/proxy
  artifacts for `setpwd|setssid|wifiset`, and the engine never calls the
  (PSK-leak-unresolved) `--wifiset` at all. Cron-ok line gets a `wlan-dev` tag
  only on state change. Suite `tests/test-f49.py` (39 checks, incl. pty mock of
  the helper and a live service run); `MESHBOX_VERSION` → **1.49.0**.
  Side catch from the sdr deploy: lighttpd answers **body-less POSTs with 411**
  (nginx is lenient) — all three dashboard buttons now send `body: ''`
  (settime already did); on sdr the keymap button would have hit this latent.
- F48 is new: **Kandidaten-Vollsonde — every apt candidate is probed and shows
  OK/NOK with answer time, plus a manual probe button.** The selector no longer
  short-circuits: each run touches every candidate in `/etc/meshbox/apt-proxy.conf`,
  measuring the **HTTP roundtrip** to the cache root (any status counts — acng's 406
  on `/` is the signature; "OK" now means the cache *service* answers over that path)
  and classifying failures as `timeout` / `refused` / `connect`. State goes to
  **schema 2**: `probes[].latency_ms/http_code/error` on every entry + `probed_utc`;
  the page renders `…:3142 OK 31 ms` green / `NOK (timeout 3.0 s)` red plus "Probed …
  ago", and schema-1 records keep "not probed" until a new run lands. Selection stays
  priority-first — the verdicts diagnose, they never switch the drop-in. New
  **non-root** loopback service `meshbox-apt-probe.service` (DynamicUser, port 8091)
  behind `POST /apt-probe`: single-flight (409) + 60 s cooldown (429), only the dry
  `--json` mode (t30 scans the artifacts for the words it must not contain), result
  sidecar `/run/meshbox/apt-probe-manual.json` kept apart from the selection book,
  every press journalled and tagged once into the cron-ok line. Button rendered only
  where the candidate file exists — the cache host (raspi-sdr) stays button-free.
  Suite `tests/test-f41.py` 71 → **96 checks** (t25–t31, incl. a live run of the real
  service); `MESHBOX_VERSION` → **1.48.0**.

## 2026-12-06

- F47 is new: **the backup mirror gets its own block on the page.** The F44
  manifest is read straight off the source side (one JSON read per cron minute, no
  mount, no subprocess) and rendered after the Storage table: last run + age, what
  the run proved, duration with the per-pass breakdown, bytes and package count, the
  two fsck return codes, every rsync pass's return code (`=24` explained as files
  changing during a live scan, anything else called an **incomplete copy**), and the
  reconstruction record's location. A run older than 8 days is **STALE in red** — a
  weekly backup that quietly stopped is the failure mode worth shouting about. No
  script and no manifest means no block; script installed but never run means
  „installed, never run" in red (the F41 lesson: an unseen mechanism is a mechanism
  nobody trusts). The manifest's UUIDs, PARTUUIDs and engine hash never reach the
  page — the repo is public, and this was the first place they could have. Suite
  `tests/test-f47.py` (36 checks, own CI step); `MESHBOX_VERSION` → 1.47.0, and
  `test-f46`'s version pin became `minor >= 46` so future features cannot break it.

- F37's announced **drill ran on schedule and green**: at `2026-12-06 03:15:08 UTC`
  the engine rebooted the box itself for a pending kernel (`6.18.60 → 6.18.65`),
  marked the boot and paired it one minute later — `reboot.json`: `kind: policy`,
  `observed: true`, no unexpected boots, no blockers, `pending_kernel` cleared. The
  weekly budget that had been raised to 2 for this window went back to 1 the same
  morning, with **no restart of anything**: the engine re-reads the box config every
  cron minute, so the page read „max 1/week … mode armed" one minute later. First
  unattended window survived; the remaining drill is booting *from the mirror*
  (plan § 6 C), which needs an announced appointment.

- F44 follow-up, found by the F47 block on the page: **`PKG_COUNT` was set but not
  exported**, so `write_manifest` (which reads its numbers from the environment)
  recorded `packages_installed: null` on every real run while the record inside the
  mirror had the number. One-line fix plus `test-f44.py` **t40**: every value the
  manifest reads via `env.get()` must be exported (67 → **68 checks**). Measured
  after the fix: incremental run 214 s, `packages_installed: 1679`, `ok: true`,
  fsck `root=0 boot=0`, target left unmounted.

- F44 grew **`--layout --yes`**, because the stick chosen as the second box's mirror
  target is a virgin one: 58.6 GB, **one** FAT partition, holding a single 33 MB
  mainboard BIOS file. `--sync` cannot use that shape — the boot contract needs p1 FAT
  as partition **number 1** plus p2 Ext4 — and the script deliberately never touches a
  partition table, so the tool could describe the problem but not fix it. `--layout`
  writes the source card's geometry (msdos, p1 fat32 512 MiB with the `lba` flag at
  8 MiB, p2 to the end) behind its own gate set, stricter than the sync gates: never
  the disk carrying the live root, never a mounted disk (a desktop automount fails it),
  big enough for source + headroom + p1, no rescue lock, uptime settled, and it
  **refuses a disk that already has the two-partition shape** — that is `--init`'s
  case, and silently repartitioning a target that looks right is how data disappears.
  The BIOS file was copied off and hashed first (identical sha256 in the copy). Two
  helper files come with it for a box with a graphical session:
  `deploy/udev-99-meshbox-mirror.rules` (hide `MIRRORBOOT`/`rootfs-mirror` from
  udisks2 — otherwise the automounter grabs the stick and the sync gate rightly
  refuses it every week) and `deploy/systemd-meshbox-mirror-10-target-disk.conf`
  (name the stick once when it is not enumerated as `sdb`; the script never guesses).
  Suite: t41–t45, **68 → 87 checks**, including the exact `parted` argv recorded
  through a fake binary and a check that the whole-disk write stays inside one function
  behind `--yes`; t27 was re-worded from „no parted" to „no partition work outside
  `do_layout`", and t35 now also scans the two new deploy files for hostnames.

- Second finding from the same box, same day: **the target stick can now be named in the
  box config** (`mirror_dst_disk`/`_boot`/`_root`, documented in
  `deploy/box-config.example.json`). The reason is an embarrassing one: the target of the
  second box is `sda`, and the hand-typed emergency command `meshbox-mirror.sh --verify`
  went looking for `/dev/sdb1` — the systemd drop-in names the stick for the **timer**,
  but it is not part of the environment of a shell a human opens. `--verify` is the
  command an emergency reaches for, so the lookup belongs in the script: the box config is
  read by every caller, an explicit `MESHBOX_MIRROR_*` environment still wins (units and
  suite unchanged), a configured disk without partitions derives `<disk>1`/`<disk>2` so
  the three names cannot come from different places, non-`/dev/` values are ignored and a
  broken config does not break the script. The gates are untouched, so a wrong name in a
  config file can still not cause a wrong write. Suite **87 → 93 checks** (t46).

- F44 follow-up, found while verifying the first mirror run: **`--verify` and
  `--fixup` now mount the target themselves**. The stick is unmounted by design — and
  in that state both modes answered „target is not mounted" with rc 1, so the one
  question an emergency asks („is this mirror bootable?") could not be answered.
  They now mount, work, and unmount only what they mounted. `--check` also reports the
  age of the last run (`last run: 0.0 d ago (ok=True …)`, or „never been mirrored"):
  a weekly mirror fails quietly first. Measured on the box: **9876 s** for the first
  full mirror, **170–282 s** per incremental run, boot chain proven, target left
  unmounted. Suite `tests/test-f44.py` 62 → **67 checks** (sub-command level with
  stub `mount`/`umount`). No engine change, so `MESHBOX_VERSION` stays 1.46.0.

- F46 is new: **"Last SNR" fills every row; stairs get their own column; both tables aligned.**
  State entries gained `snr_db` (SNR of the most recent sighting; never regressed by older
  re-served events), the SNR column became **Last SNR (dB)** with live values in full colour and
  history dimmed (title = sighting minute) — rows not in this run's reply are no longer empty.
  Stair and dB number moved into separate cells (bars align), and both neighbor tables share one
  `<colgroup>` (MeshCom gained an empty Node column + "Last seen" header) so their columns line
  up. `MESHBOX_VERSION` → 1.46.0. Suite `tests/test-f46.py` (18 checks, own CI step);
  `test-f28`/`test-f30`/`test-f32` assertions updated to the new markup.

## 2026-12-05

- F45 is new: **software version + git footer** — the engine now carries a SemVer
  number (`1.45.0`; minor = F-number of the newest feature, patch = fix-only
  deployments, major = breaking config/state-format changes) and every page ends
  with `meshbox v1.45.0 · git <commit> · github.com/sho81/meshbox`. The commit
  hash is not baked into the source: the deploy writes `git rev-parse HEAD` to
  box-local `/var/lib/meshcore/git-rev.txt` (relocated by box-config key
  `git_rev_file`), read fresh each run; anything but a 7–40 char hex renders
  `unknown`. Suite `tests/test-f45.py` (17 checks, own CI step); `test-f21` and
  `test-f32` build pages from `HTML_TEMPLATE` directly and gained the new
  `version_footer` argument.
- F44 is new: **a bootable mirror of the box onto the second USB stick**
  (`deploy/meshbox-mirror.sh`, `.service`, `.timer`, suite `tests/test-f44.py`
  with 62 checks, own CI step). The old backup of this box was „SD Card Copier",
  which is not even installed — the copy on the stick came from a card reader on
  another machine and was five weeks behind. Two findings from measuring before
  the first run: that copy carried the **same ext4 UUID as the running SD card**
  *and* the same FAT volume ID, so `/dev/disk/by-uuid/<root uuid>` resolved to the
  **stick**, not to the live root (only PARTUUID addressing in `cmdline.txt`/`fstab`
  kept the box off it); and `blkid` reports a vfat volume ID as `UUID` —
  `-s SERIAL` is empty there, so the first version of the collision gate never
  fired. `--init --yes` re-creates both target file systems with fresh IDs and
  distinct labels and leaves the partition table (and both PARTUUIDs) alone.
  The plan's time budget was wrong by an order of magnitude: `dd … conv=fdatasync`
  on that stick measures **2.2 MB/s** (read 29.3 MB/s, USB 2.0), and the first real
  `--sync` moved data at 0.6–0.8 MB/s effective — over 5.4 GB / 176 600 files that is
  **hours, not the „4–8 min"** the plan assumed. Hence the bounded
  (`TimeoutStartSec=6h`), deprioritised unit. The timer is staged but **not enabled**: a
  few green manual runs first. Docs: ops book § 4.10 (new), § 4.6 corrected as a
  historical note.
- Fixed in `boot-journal-snapshot.py`: pruning globbed `boot-*.log`, which also matches
  `boot-list.log`, the one-line-per-boot counter. Two consequences - `KEEP` counted the
  counter file as a snapshot (one journal too few), and at a small `KEEP` the counter file
  was old enough at prune time to be deleted, restarting the boot history silently. This is
  what turned CI red: the pruning order depends on mtime, and the runner's mtime resolution
  differs from a workstation's, so the same test picked a different victim. Pruning now
  matches `boot-<12 hex>.log` only and sorts by `(mtime, name)`, so a filesystem that stores
  mtime per second cannot make the choice depend on directory order. Verified by a scenario
  run: after six boots with `KEEP=3` exactly three journals remain, `boot-list.log` keeps all
  six lines, and forcing equal mtimes keeps the outcome identical. New check in
  `tests/test-f39.py` (57 checks).

- Fixed a second live finding in the nft artifact: applying it twice left **two copies
  of every rule** in the kernel, because `nft -f` adds objects instead of replacing them
  (install run plus `systemctl restart nftables` on the cache host did exactly that). Not
  cosmetic — a packet refused by the first `limit rate` bucket was accepted by the second,
  i.e. about twice the intended Hamnet rate. The file now declares its own table empty and
  deletes it before the real block, so it resets itself; no `flush ruleset`, which would
  also remove a firewall owned by someone else on the same host. Verified on the host: two
  applies and a service restart keep 3 rules on port 3142, and the 200/403 behaviour is
  unchanged. Two new checks in `tests/test-f41.py` (71 checks).

- F41 is **live on two machines** (the Hamnet lane is the one piece still missing, so the site
  has never used it): `apt-cacher-ng 3.7.4` on the cache host with this repo's config as
  `local.conf` and the distro `acng.conf` renamed to `.dpkg-dist` (its ~12 `Remap-` lines merge
  with ours, a drop-in cannot close them), the nft source ACL in its own table enabled at boot,
  `AdminAuth` set in `security.conf` (the password stays on the host), and on the box the
  selector, the candidate list, the apt drop-in plus `apt_source_names` in `box-config.json`.
  `apt-daily.timer` / `apt-daily-upgrade.timer` are masked: the maintenance window stays the only
  thing that puts package traffic on the radio.
- First index over the cache: 20.8 MB in 110 s, index age 28 d to 0 d. The page row reads
  `Package source | ok -> <cache host>` with address, selection time, index age and candidates.
- Fixed from the live dry-run: the MSS clamp matched `ip saddr @hamnet` in the output hook, where
  the SYN/ACK's peer is the **destination** — the rule could never have matched. New check in
  `tests/test-f41.py` (69 checks); suites re-run against the engine installed on the box.
- Not done on purpose: no `apt-get upgrade` yet (139 packages are upgradable, no newer kernel
  than the running one), and the airOS port-forward is the operator's step.
- **F42 deployed (engine md5 `c96f60aa…` on the box, repo/working copy/mirror byte-identical; first run created `os-facts.json`; side finding: the masked `apt-daily*.timer` units carried `failed` flags — cleared via `systemctl reset-failed`, system back to running/0):** new `Operating system` block above `Network
  interfaces` — distro, kernel+arch, board model, memory, load, systemd state/failed units,
  open updates from the local apt index (cached 30 min in `os-facts.json`, red when the
  counter itself goes stale), last dpkg action; the `Package source` block moved directly
  below it, and it gained the `Maintenance window` row (configured slot + countdown /
  "open now") as the honest static answer to "when does apt run next" — F41's manual-window
  decision stands, no timer, no unattended-upgrades. `tests/test-f42.py` (25 checks); all
  existing suites re-run green (f18/f19 fail identically before and after — path
  resolution when invoked from tests/, unrelated).

- **F43 deployed the same evening:** one table design — the `table.kv` rule
  (Operating system, Package source, Reboot policy, Boot guard, header facts) changed
  from centered compact (`width:auto; margin:0 auto`) to full width flush left
  (`width:100%; margin:0 0 14px`), matching every sortable table on the page; labels
  were already left-aligned, row borders now line up page-wide, `td.num` stays right.
  `tests/test-f43.py` (6 checks).

## 2026-12-04

- F41: **package source over Hamnet** — artifacts and engine view in the repo, **nothing
  deployed on any machine yet**. One cache host, one lane (decision of this date): apt-cacher-ng
  on the SDR Pi at home, reached from the Hamnet through a port-forward on our gateway node;
  the drafted second lane to the smart-home Pi (`:3143`) was rejected — it would have hung
  on the same airOS node. New in `deploy/`: `apt-cacher-ng-meshbox.conf`,
  `apt-proxy.conf.example`, `meshbox-apt-proxy-select.sh`, `apt.conf.d-99-meshbox-hamcache`,
  `nft-meshbox-aptcache.nft`. The engine gained a read-only `Package source` block
  (`apt-proxy.json` → page + ok-line); it never probes a proxy itself, so no cron minute is
  spent on the radio. Plain `http` only (AFuV § 16: nothing encrypted on the Hamnet path, and
  apt's signatures already carry the integrity), no `unattended-upgrades`, no route or
  interface on the box. New `tests/test-f41.py` (68 checks) + CI step. Pending before
  anything runs: install on the cache host, the airOS port-forward (operator), the drop-in
  on the box.
- Privacy of this repository: it is public, so it may carry the mechanism but never the
  station. Every address in code, docs and tests is now an example from the RFC 5737
  documentation ranges, every MAC is locally administered (`02:…`), machine names are
  placeholders, and the other operators' callsigns are gone. Which cache host sits behind
  which address comes from `apt_source_names` in `box-config.json` instead of the source.
  `tests/test-f41.py` (t24) fails the build when a site address (a `192.168/16` address or a
  `44.x` host more specific than the public aggregate prefixes) or a real MAC appears
  anywhere in the tree.

## 2026-12-02

- F37: **reboot policy** — first run on DK0MAV, and the first run taught more than
  the plan did. The engine now reboots the box for a pending kernel inside a
  maintenance window (`Sun 03:15` UTC, 90 min tolerance) and can end the F36 ladder
  with a fourth rung; gates (battery `U_Bat ≥ 3800 mV`, SoC ≤ 70 °C, `/` ≥ 150 MB,
  piups log ≤ 120 s, tracked interface with IPv4, no self-heal episode running) and
  a budget (1 reboot per 7 d, ≥ 20 h apart, 1 per episode) decide, `dry_run: true`
  ships by default. `reboot.json` + `reboot-marker.json` make every reboot
  accountable, an unmarked boot is shown as *unexpected boot*. Hard rule on this
  box, enforced in sudoers / engine / CI: **never a shutdown, only a reboot**
  (`Pi 3 B+` has no WoL and the PiUSV+ has no wake register). New
  `deploy/sudoers-meshbox-no-shutdown`, new `tests/test-f37.py`, engine, `README.md`
  and `FEATURES.md` updated.
- F37 drill (window moved to +2 min, engine rebooted itself on purpose): the box
  came back **and rebooted again at every boot**, one cycle every ~45 s, until it
  answered on no path. The engine log settles the blame: it issued **one** reboot
  (`reboot: now (policy)`, 15:53:08 UTC) and paired the boot after it correctly
  (`policy boot detected`, pending kernel cleared); every later boot ran a single
  pass and requested nothing. **The loop was the F37 hardening, not the engine** —
  the panic sysctl file left `/etc/sysctl.d` at 15:55:48 UTC, boots after that
  still reset with `kernel.panic = 0`, and the storm ended ~20 s after `watchdog`
  was stopped and masked (16:07:31 UTC, last storm boot logged 16:07:10). The
  watchdog service drove those resets; which condition inside it fired is not
  proven. The boot journal is no help for a storm like this: without an RTC
  every boot starts on a stale clock and journald merged all those boots into
  one entry.
- Engine bugs found in the review afterwards — all real, none of them the cause
  of this loop, all covered now: the **budget entry was saved after
  `systemctl reboot`** and the shutdown killed the process before that write (t35);
  there was **no guard against a reboot that changed nothing**, so a boot still
  running the old kernel now blocks further reboots with *needs a human* (t36,
  t37); a dry-run used to leave an attempt behind (t38); boot pairing used
  `now - uptime`, which is meaningless before the first time sync (t40).
- F37 prerequisite learned from the same drill: the box answered under a different
  address afterwards (`198.51.100.20` → `198.51.100.24`), so both access paths were
  gone at once. `reboot.reserved_v4` is now a hard gate — policy blocks and
  `reboot_execute()` refuses without it (t39). Before F37 goes live on DK0MAV:
  DHCP reservation `02:00:00:00:00:02` → `198.51.100.20` at the router
  (with the site's other operators), then `reserved_v4` in `box-config.json`.
- Rollback of the F37 hardening on DK0MAV the same day: `kernel.panic_on_oops=1`
  (sysctl file → `/root/95-meshbox-panic.conf.disabled`) and the BCM2835 watchdog
  (`systemctl stop/disable/mask watchdog`, `/etc/watchdog.conf` →
  `/root/f37-off/`) are off again; `kernel.panic=0`, `kernel.panic_on_oops=0` and
  `watchdog` masked are the verified state now. Both artifacts stay mirrored in
  `deploy/` with the caveat written into them: the same switches that recover a
  lockup also turn a busy boot into a reset, and a reset costs a box on battery a
  DHCP round it may not win. The sudoers deny-rule stays in place.
- Recovery after the storm: the box was unreachable from 16:07 UTC and came back
  on its own at 18:16 UTC, since then stable on `198.51.100.20` (wlan0 profile
  *Curiosity*), dashboard 200, cron healthy, `U_Bat` 4215 mV / `U_Ext` 13.0 V /
  `throttled=0x0`. The fixed engine (`6b5c4bf6…`, previous `7429f11f…` kept as
  `.bak-20261202-f37b`) is installed with F37 off (`enable: false`,
  `dry_run: true`, window `Sun 03:15`, `reserved_v4` preset). Open finding from
  the same logs: the mc2 node list went from 1 raw entry to 0 at 15:54 and is
  still empty — the mesh side needs a look independent of F37. (Closed the same
  evening: the list repopulated, `1 raw entry` since ~20:45 UTC.)
- Why the box was gone for 2 h 09 min, settled by the user the same evening: the
  box had been **moved twice that day and was unpowered both times**. The PiUSV+
  forensic log on the USB stick and the engine log show the same gap, and the
  clock at the 18:16 boot started from the last written time (16:07 UTC) — a
  power gap, not a network gap, and no battery/protection suspicion needed.
- F38: **header facts block + "Next reboot …" line** — the page answered "when did
  this box boot?" but never "when will it reboot?", which during the storm above
  made it impossible to see from the dashboard whether the policy was armed,
  blocked or off. The header is now one small table (MeshCore / MeshCom identity,
  `Started`, `Updated`, `Next reboot`) in the same look as the sections below it,
  and the new line uses the `Started` format: `2026-12-13 03:15 UTC (in 3 d 5 h)`,
  `not planned (no kernel pending)`, `not planned (policy off)`,
  `held: U_Bat 3712 mV < 3800 mV`, `needs a human (a reboot for this kernel
  changed nothing)`. It is rendered whenever a state can be read — so a disabled
  policy is visible as disabled instead of invisible. The Reboot policy section
  became a facts table too, and the boots the engine saw are a sortable table
  (`When | Kind | Reason | rc | Boot started`) with the unexpected ones in red.
  New `tests/test-f38.py` (33 checks).
- F39: **boot guard + journal hardening** — the storm's second lesson: with
  `reboot.enable=false` not even the engine noticed thirteen resets in thirteen
  minutes, and journald stayed silent about the boots that died — the real
  cause: Raspberry Pi OS ships `Storage=volatile`, the journal lived in RAM and
  died with every boot, sync interval was only half the story. The engine now keeps a boot history every cron minute, armed or not
  (`boot-history.json`, fsynced, durations from `/proc/uptime` — no RTC maths),
  and three boots within 20 min of boot time write `rescue.lock`: F37 refuses
  every reboot (`-6`), the F36 ladder's fourth rung too, and the header says
  `needs a human (boot storm: rescue lock in place)`. Out: delete the lock (the
  decision holds until a *new* short boot) or auto-clear after 120 quiet
  minutes — a relocation is not a fault. Journal stays on the card but syncs
  every 30 s, uncompressed, capped 64 M (`deploy/journald-10-meshbox.conf`);
  new `boot-journal-snapshot.py` + unit archives the previous boot's journal and
  a boot counter on the USB stick; stick mount moves to `data=ordered`
  (`etc-fstab`, drop-in). Watchdog/`panic_on_oops` hardening deliberately
  deferred until a measured return-to-service drill. New `tests/test-f39.py`
  (51 checks).
- Test harness, found while checking whether "CI green" meant anything: three
  suites (`test-f33`, `test-f34`, `test-f35`) printed `FAIL …` but exited 0, and
  one of them had a failing check — a bare hex MAC was shown as `44:1b:…`
  instead of the colon form the F34 tooltip promises (`serial_cell_html` now
  upper-cases the normalized MAC). All suites now return a nonzero exit code
  when a check failed, so a printed failure really turns the build red.

## 2026-11-30

- F36: **network self-heal** — the cron engine now acts on the F26 snapshot instead of only
  displaying it: the tracked interface (`net_heal.iface`, default `wlan0`) counts as down while it
  carries no IPv4 (a missing interface counts too), and after 5 minutes it walks a fixed repair
  ladder — link bounce → brcmfmac driver reload → NetworkManager reconnect — one step per 10
  minutes, max 6 attempts and never beyond the ladder. The reload removes both chip flavour
  modules (`brcmfmac_cyw` on the Pi 3B+, `brcmfmac_wcc` on the Pi 4B) before `brcmfmac`/`brcmutil`
  — each holds the reference — and `modprobe brcmfmac` pulls the right flavour back. Repair commands go through `sudo -n` with an
  **absolute path** and an **allowlist** (`ip`, `modprobe`, `nmcli`, `wpa_cli`, `sleep`); the ladder
  is fixed in the engine, `box-config.json` (`net_heal`) only retunes thresholds and `"iface": ""`
  disables the feature. An unreadable `ip -j` snapshot is never repaired on. Bookkeeping in
  `<state-dir>/net-heal.json`, a note under the network table (red outage + attempts), and a
  `net-heal …` tag in the ok-line. Trigger: the 2026-11-29 stall of `wlan0` (brcmfmac stopped
  answering after the AP moved to a DFS channel — 26 h without IPv4 while the page kept showing it);
  new `tests/test-f36.py` (42 checks)

## 2026-11-28

- F35: **automatic node names from the map lookup** — the key refresh also
  stores `adv_name` for known prefixes (`mesh-names-auto.json`); engine
  name priority: auto < mesh-node-names.json < box-config node_names;
  new `tests/test-f35.py` (7 checks), `test-f33.py`/`test-f31.py` extended
- F33: **gzipped full-list snapshots** — the node key lookup keeps the whole
  public map list as `keymap-snapshot-YYYYMMDD-HHMM.json.gz` (was: matched
  keys only); teed during download, swapped in atomically only after
  validating HTTP 200 + clean gzip EOF + >=1 node, failed runs never touch
  existing files, two newest snapshots kept for rollback; status JSON gained
  `snapshot`/`snapshot_bytes`, new `tests/test-f33.py` (13 checks)
- F34: **USB serial strings + chip MAC in the tables** — new "Serial / MAC"
  column in the USB serial devices table (native-USB ESPs expose the chip MAC
  as the USB serial string; bridge chips expose their own serial, tooltip says
  why no MAC is visible); watchdog Details rows append `SN <serial>` so any
  tracked stick is identifiable; new `tests/test-f34.py` (10 checks)
- Fix (F12 watchdog): a device that **stays** OFFLINE no longer re-stamps its
  transition time every run — the "Since (status age)" column now shows the
  true offline duration instead of a permanent "0 s ago"; `last_seen`/state
  shapes unchanged, new `tests/test-core.py` t11b

## 2026-11-23

- F27: **per-box overlay config** — optional `box-config.json` next to the
  engine overrides title, station identity strings, `ports_glob` (ttyACM
  serial family works end-to-end now, incl. F24 settime targets) and
  `www_dir`; defaults unchanged, so the first box needs no file and its
  page stays byte-identical. `deploy/README.md` documents a config-only
  re-brand deployment; new `tests/test-f27.py`
- F28: **nodes table initial sort = Last seen** (freshest first, indicator
  arrow included); other tables keep their initial sort; new `tests/test-f28.py`
- F29: **node_names inside box-config.json** — manual key-prefix → name map
  merged over mesh-node-names.json (config wins; file optional); new
  `tests/test-f29.py`. Name-resolution how-to (public map.meshcore.io API)
  documented in `deploy/README.md`; example name map switched to
  fictitious key prefixes (privacy)
- F30: **signal stairs** — 8-step Unicode staircase (▁..█) visualizes each
  live SNR (scale −20..+8 dB, per-box `bar_min`/`bar_max`), dB number and
  Best/Worst columns untouched; new `tests/test-f30.py`
- F31: **map.meshcore.io deep links** — node names link to the official map
  when the full public key is known locally (`mesh-keys.json`, prefix→key);
  `mesh-keymap.py` refreshes it from the public map list (~19 MB gzipped,
  streamed), dashboard button + `/keymap-update` service route (single-flight,
  15 min cooldown) + "Last node lookup" status label; optional `node_link_url`;
  new `tests/test-f31.py`
- F32: **MeshCom Neighbors table** — second sortable table fed by the MeshCom
  console `--mheard` (433 side): station, last heard, live SNR with stairs,
  best/worst, sightings, GW badge; all-stations-ever state in
  `meshcom-nodes-ever.json` (the device only keeps 12 h); new `tests/test-f32.py`

## 2026-11-21

- F26: **Network interfaces section** — one row per interface (lo omitted):
  state, MAC, all IPv4/IPv6 addresses with scope labels and lease hints,
  default-route tag + gateway footer, Hamnet static routes as footer line;
  sourced from `ip -j addr show`/`ip -j route show` (two iproute2 JSON
  dialects handled); new `tests/test-f26.py`

## 2026-11-06

- F24: manual time sync redesign — "set from your device" button in every
  Clock & NTP row (flat black/green `.tbtn`); serial targets queue a marker
  that the engine applies+verifies on the next run (`time <epoch>` on
  MeshCore, `--settime` in device-local time on MeshCom); new "local device
  time" row; Pi row pinned first at every sort; Δ 0 renders `0s`;
  new `tests/test-f24.py`
- F25: **Temperatures section** — one row per thermal source (single SoC
  sensor on the Pi 3 B+), current reading + permanent absolute min/max with
  date+time (UTC) in `temps-ever.json`; sysfs-first with `vcgencmd`
  fallback; new `tests/test-f25.py`

## 2026-11-02

- F22: atomic publish of `neighbors.html` (tmp + `os.replace`); new `tests/test-f22.py`
- F23: `log()` sanitizing (printable ASCII only) + monthly log rotation
  (`deploy/logrotate-d-mesh-neighbors`); new `tests/test-f23.py`
- Tests: `test-core.py` backfills regression coverage for the pre-F18 features
  (F1/F4/F7/F8/F11/F12), `test-services.py` covers the companion daemons
  (F13/F16); GitHub Actions runs all 7 suites on every push

## 2026-10-31

- F20: CONFIG block (refactor, no behavior change)
- F21: station identity line + "MeshCore Neighbors" heading; new `tests/test-f21.py`

## 2026-10-26

- F17: full date in the power table's update cells
- F18: "Started" uptime line; `tests/test-f18.py`
- F19: Storage section (all persistent disks); `tests/test-f19.py`

## 2026-10-11

- F12: USB device watchdog
- F13: Clock & NTP always shown + emergency `/settime` time sync
- F14: section order (power last)
- F15: UPS debug log moved to a USB stick
- F16: tmpfs live log + `piups-log-relay` (≈98 % less stick writes)

## 2026-10-10 — initial dashboard (F1–F11)

- Baseline engine, sortable neighbor table, all-nodes-ever history, port
  role classification + swap robustness, clock auto-sync, merged nodes
  table, pre-sorted tables, PiUPS+ / Power section
