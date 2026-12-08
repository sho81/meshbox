#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""F41 regression suite — package source over Hamnet (one lane, one cache host).

Plan: DK0MAV-Apt-Cache-Hamnet-Plan-F41.md. Nothing of F41 is deployed on the box
yet; this suite pins the artifacts and the engine's view of them, so the first
window run cannot be the first time these files are read by anything.

  t1   candidate list has exactly the two intended entries (LAN + 203.0.113.30:3142)
  t2   forbidden targets are absent from the active lines: the box's own uplink node
       (203.0.113.31), the box itself (198.51.100.20), any :3143 second lane
  t3   cache config: default port, empty Proxy, ForceManaged on, no CONNECT tunnel
  t4   cache config: exactly the three repositories the box actually uses, http only
  t5   cache config: bounded by age/versions, and no invented size directive
  t6   nft artifact: own table, Hamnet prefixes as a set, no 44/8, no nat table
  t7   nft artifact: MSS clamp for Hamnet peers only (the airOS gap, plan § 10.4)
  t8   selector: only tools the box has (no nc/jq), timeout-guarded python3
       probes (TCP + HTTP GET /), archives on the USB stick
  t9   selector: all candidates dead -> rc 1, drop-in untouched, state says
       unreachable with an error class (F48: schema 2, probed_utc, latency_ms)
  t10  selector: live listener -> selected, drop-in written, and (F48) every
       later candidate is probed anyway (no short-circuit)
  t11  selector: index date read from the fetched InRelease files
  t12  selector: --note-index/--cache-disk extend the record without losing the choice
  t13  selector: --print writes nothing
  t14  drop-in template: safe default (no proxy), stick archives, no unattended job
  t15  engine: state loader tolerates missing/corrupt files
  t16  engine: no record -> the page says the selector never ran (no silent hole)
  t17  engine: ok record shows address, cache host name and age of the selection
  t18  engine: unreachable candidate shouts and names the address still configured
  t19  engine: index age arithmetic, junk-safe; warn threshold honoured
  t20  engine: page integration (<h3>Package source</h3>) and the None switch
  t21  engine: ok-line tag stays quiet while the source works
  t22  repo: no 44 route/interface/NM change anywhere — the box stays an endpoint
  t23  repo: no unattended-upgrades, no https target in the apt chain
  t24  privacy: repo carries the mechanism, never the station (IP/MAC scan)
  t25  F48 selector: --json writes nothing, prints a parsable schema-2 record
  t26  F48 selector: --json with nobody reachable -> rc 1, selected null
  t27  F48 probe: an HTTP 406 from the cache root counts OK (latency measured)
  t28  F48 engine: candidates render OK ms / NOK (timeout 3.0 s); schema-1
       records keep "not probed"; manual probe line + gated button
  t29  F48 engine: manual-probe cron tag fires exactly once per probed_utc
  t30  F48 service: powerless by scan (no apt call, no drop-in path), non-root
       unit, the 8091 route exists only on the F50 admin listener,
       single-flight + 60 s cooldown
  t31  F48 service: live run — POST /apt-probe probes, sidecar lands, the
       second press inside the cooldown is refused (429)

Run:  python3 test-f41.py [engine-path]
Defaults resolve for both the repo root and the flat staging layout; the suite only
runs with deploy/ present next to it (same rule as test-f37.py).
"""
import importlib.util
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
PASS = []


def check(name, cond, info=""):
    if cond:
        PASS.append(name)
        print(f"PASS {name}")
    else:
        print(f"FAIL {name} {info}")
        sys.exit(1)


def _find(name):
    for cand in (os.path.join(HERE, name), os.path.join(os.path.dirname(HERE), name)):
        if os.path.isfile(cand):
            return cand
    raise SystemExit(f"{name} not found next to this suite")


ENGINE = sys.argv[1] if len(sys.argv) > 1 else _find("mesh-neighbors.py")
DEPLOY = os.path.join(os.path.dirname(ENGINE) if os.path.dirname(ENGINE) else HERE, "deploy")
if not os.path.isdir(DEPLOY):
    DEPLOY = _find(os.path.join("deploy", "meshbox-apt-proxy-select.sh"))
    DEPLOY = os.path.dirname(DEPLOY)


def artifact(name):
    path = os.path.join(DEPLOY, name)
    if not os.path.isfile(path):
        return None, ""
    with open(path, encoding="utf-8") as f:
        return path, f.read()


def active_lines(text):
    """Config lines with comments and blanks removed."""
    out = []
    for ln in text.splitlines():
        ln = ln.split("#", 1)[0].strip() if not ln.strip().startswith("#") else ""
        if ln:
            out.append(ln)
    return out


def code_only(text):
    """Full-line comments dropped — enough for 'is this tool/command actually used'
    questions, where the comment is exactly the place that explains why it is NOT
    used (e.g. 'the box has no nc'). Inline comments are left alone: a shell script's
    `%%#*' is code, and guessing is worse than a narrow check."""
    return "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("#"))


spec = importlib.util.spec_from_file_location("mn", ENGINE)
mn = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mn)

td = tempfile.mkdtemp(prefix="f41-")
NOW = datetime(2026, 12, 6, 4, 0, tzinfo=timezone.utc)

CAND_PATH, CAND = artifact("apt-proxy.conf.example")
CACHE_PATH, CACHE = artifact("apt-cacher-ng-meshbox.conf")
NFT_PATH, NFT = artifact("nft-meshbox-aptcache.nft")
SEL_PATH, SEL = artifact("meshbox-apt-proxy-select.sh")
APT_PATH, APT_TMPL = artifact("apt.conf.d-99-meshbox-hamcache")
PROBE_PATH, PROBE = artifact("meshbox-apt-probe.py")      # F48 button service
UNIT_PATH, UNIT = artifact("meshbox-apt-probe.service")   # F48 unit
NGINX_PATH, NGINX = artifact("nginx-sites-enabled-default.conf")
ADMIN_NGINX_PATH, ADMIN_NGINX = artifact("nginx-mesh-admin.conf")   # F50 admin listener
check("t0 all F41+F48 artifacts exist",
      all(p for p in (CAND_PATH, CACHE_PATH, NFT_PATH, SEL_PATH, APT_PATH,
                      PROBE_PATH, UNIT_PATH, NGINX_PATH, ADMIN_NGINX_PATH)),
      str([CAND_PATH, CACHE_PATH, NFT_PATH, SEL_PATH, APT_PATH,
           PROBE_PATH, UNIT_PATH, NGINX_PATH, ADMIN_NGINX_PATH]))

# ------------------------------------------------------------- t1/t2 candidates
entries = []
for ln in CAND.splitlines():
    body = ln.split("#", 1)[0].strip()
    if body:
        entries.append(body)
check("t1 candidate list has exactly the two intended entries",
      entries == ["198.51.100.30:3142", "203.0.113.30:3142"], json.dumps(entries))
check("t1 one cache host behind both candidates (one lane, plan § 9)",
      all(e.split(":")[0] in ("198.51.100.30", "203.0.113.30") for e in entries),
      json.dumps(entries))
check("t2 the box's own uplink node is never a proxy target (plan § 10.2)",
      not any("203.0.113.31" in e for e in entries), json.dumps(entries))
check("t2 the box is not offered as its own proxy",
      not any("198.51.100.20" in e for e in entries), json.dumps(entries))
check("t2 no second lane: no :3143 in an active candidate line",
      not any(e.endswith(":3143") for e in entries), json.dumps(entries))
check("t2 every candidate is plain http (host:port, no scheme, no https target)",
      all(re.fullmatch(r"\d+\.\d+\.\d+\.\d+:\d+", e) for e in entries)
      and "https://" not in CAND and "Acquire::https" not in CAND, CAND[:60])

# ------------------------------------------------------------ t3/t4/t5 cache
cache_lines = [ln.strip() for ln in CACHE.splitlines() if ln.strip()
               and not ln.lstrip().startswith("#")]
kv = {}
for ln in cache_lines:
    if ":" in ln:
        k, v = ln.split(":", 1)
        kv[k.strip()] = v.strip()
check("t3 cache keeps the default port and binds v4 only",
      kv.get("Port") == "3142" and kv.get("BindAddress") == "0.0.0.0",
      json.dumps({k: kv.get(k) for k in ("Port", "BindAddress")}))
check("t3 no upstream proxy chained (this host's internet only)",
      "Proxy" in kv and kv["Proxy"] == "", json.dumps(kv.get("Proxy")))
check("t3 ForceManaged on: only remapped repositories are served",
      kv.get("ForceManaged") == "1", json.dumps(kv.get("ForceManaged")))
check("t3 CONNECT tunnelling switched off (empty value beats the built-in default)",
      "PassThroughPattern" in kv and kv["PassThroughPattern"] == "",
      json.dumps(kv.get("PassThroughPattern")))

remaps = {ln.split()[0].rstrip(":"): ln for ln in cache_lines if ln.startswith("Remap-")}
check("t4 exactly the three repositories the box's sources.list.d names",
      set(remaps) == {"Remap-meshdeb", "Remap-meshsec", "Remap-meshrpi"},
      json.dumps(sorted(remaps)))
check("t4 those three cover the box's real URIs",
      all(needle in " ".join(remaps.values()) for needle in
          ("deb.debian.org/debian", "deb.debian.org/debian-security",
           "archive.raspberrypi.com/debian")),
      json.dumps(list(remaps.values())))
check("t4 no https anywhere in the cache config (AFuV § 16: plain, inspectable)",
      "https://" not in CACHE and "https:" not in " ".join(cache_lines), "")
check("t4 no stock remap left reachable from this drop-in (documented rename step)",
      "acng.conf.dpkg-dist" in CACHE and "dpkg-dist" in CACHE, "")

check("t5 age/versions bounded, rate capped on the internet side",
      int(kv.get("ExThreshold", "0")) >= 14 and kv.get("KeepExtraVersions") == "0"
      and 200 <= int(kv.get("MaxDlSpeed", "0")) <= 600,
      json.dumps({k: kv.get(k) for k in ("ExThreshold", "KeepExtraVersions",
                                         "MaxDlSpeed")}))
check("t5 no invented size directive (3.7.4 has none) — disk control is documented",
      not re.search(r"^\s*MaxSize", CACHE, re.M)
      and "acngtool shrink" in CACHE, "")
check("t5 the daily expiration stays alive (ReportPage kept, plan § README.Debian)",
      kv.get("ReportPage") == "acng-report.html", json.dumps(kv.get("ReportPage")))
check("t5 secrets stay off git (AdminAuth lives in security.conf on the host)",
      "AdminAuth" in CACHE and "AdminAuth:" not in " ".join(cache_lines), "")

# ------------------------------------------------------------------ t6/t7 nft
check("t6 own nft table, nothing of Docker/iptables-nft touched",
      "table inet meshbox_aptcache" in NFT and "table ip nat" not in NFT.split("#", 1)[0]
      and "chain prerouting" not in NFT and "hook forward" not in NFT
      and "hook prerouting" not in NFT, "")
check("t6 Hamnet prefixes as one set: 44/9 and 44.128.0.0/10",
      "44.0.0.0/9" in NFT and "44.128.0.0/10" in NFT, "")
check("t6 44/8 is not allowed (AMPRnet is not our net, plan § 9)",
      "44.0.0.0/8" not in NFT.split("NOT 44.0.0.0/8")[0], "")
check("t6 the service port is filtered with a counter, everything else falls through",
      "tcp dport 3142" in NFT and "counter drop" in NFT, "")
check("t7 MSS clamp for Hamnet peers only (airOS cannot clamp)",
      "tcp option maxseg size set 1360" in NFT
      and re.search(r"chain clamp \{[^}]*hook output", NFT, re.S) is not None
      and "ip daddr @hamnet tcp option maxseg" in NFT, "")
check("t7 the clamp matches the peer, not this host (saddr in output would never match)",
      "ip saddr @hamnet tcp option maxseg" not in NFT, "")
check("t7 a rate limit exists because airOS has none",
      "limit rate" in NFT, "")
_nft_code = "\n".join(l for l in NFT.splitlines() if not l.lstrip().startswith("#"))
_open_block = re.search(r"^table inet meshbox_aptcache \{$", _nft_code, re.M)
check("t7 re-applying cannot stack rules (nft -f adds objects, it does not replace)",
      "table inet meshbox_aptcache { }" in _nft_code
      and _open_block is not None
      and _nft_code.index("delete table inet meshbox_aptcache") < _open_block.start(),
      "doubling the limit rule would let ~2x the intended Hamnet traffic through")
check("t7 the reset is scoped to our own table, no flush ruleset",
      "flush ruleset" not in _nft_code, "")

# ---------------------------------------------------------------- t8 selector
check("t8 selector uses only tools the box has (no nc, no jq)",
      not re.search(r"\bnc\b|\bjq\b", code_only(SEL)), code_only(SEL)[:80])
check("t8 probes are python3 TCP+HTTP GET / behind a timeout guard (F48)",
      "timeout --preserve-status" in SEL and "socket.create_connection" in SEL
      and "GET / HTTP/1.0" in SEL and 'out["error"] = "timeout"' in SEL, "")
check("t8 F48: latency_ms + error class are in every probe record",
      '"latency_ms"' in SEL and '"http_code"' in SEL
      and '"refused"' in SEL and '"no http response"' in SEL, "")
check("t8 the dry modes are documented (--print and the F48 --json)",
      "--print" in SEL and "--json" in SEL, "")
check("t8 archives go to the USB stick, never to /",
      '/var/log/piupsmonitor-logs/apt-archives' in SEL
      and 'Dir::Cache::archives \\"$ARCHIVES\\"' in SEL, "")
check("t8 no timer, no unit, no cron entry in the selector",
      "systemctl" not in SEL and "crontab" not in code_only(SEL), "")
check("t8 selector documents the window, not an automatic run",
      "maintenance window" in SEL and "--print" in SEL, "")

run_env = dict(os.environ)


def run_selector(args, env):
    return subprocess.run(["bash", SEL_PATH] + args, env=env, cwd=td,
                          capture_output=True, text=True, timeout=60)


dead = os.path.join(td, "dead.conf")
with open(dead, "w", encoding="utf-8") as f:
    f.write("# both closed: port 1 answers with ECONNREFUSED, no network needed\n"
            "127.0.0.1:1     # dead\n127.0.0.1:2 # dead\n")
lists = os.path.join(td, "lists")
os.makedirs(lists, exist_ok=True)
with open(os.path.join(lists, "deb.debian.org_debian_dists_trixie_InRelease"),
          "w", encoding="utf-8") as f:
    f.write("Origin: Debian\nSuite: trixie\nDate: Fri, 06 Nov 2026 10:47:25 UTC\n")
base_env = dict(run_env)
base_env.update({"MESHBOX_APT_CANDIDATES": dead,
                 "MESHBOX_APT_STATE": os.path.join(td, "apt-proxy.json"),
                 "MESHBOX_APT_DROPIN": os.path.join(td, "99-meshbox-hamcache"),
                 "MESHBOX_APT_LISTS": lists,
                 "MESHBOX_APT_ARCHIVES": os.path.join(td, "archives"),
                 "MESHBOX_APT_PROBE_TIMEOUT": "2"})

r = run_selector([], base_env)
st1 = {}
if os.path.isfile(base_env["MESHBOX_APT_STATE"]):
    with open(base_env["MESHBOX_APT_STATE"], encoding="utf-8") as f:
        st1 = json.load(f)
check("t9 all candidates dead -> rc 1", r.returncode == 1,
      f"rc={r.returncode} err={r.stderr[:120]}")
check("t9 nothing was written to apt", not os.path.isfile(base_env["MESHBOX_APT_DROPIN"]),
      "")
check("t9 state records both probes as unreachable, each with an error class",
      st1.get("reachable") is False and len(st1.get("probes") or []) == 2
      and all(p.get("reachable") is False and p.get("error") == "refused"
              for p in st1["probes"]), json.dumps(st1)[:300])
check("t9 F48: schema 2, probed_utc, and a latency on every probe",
      st1.get("schema") == 2 and bool(st1.get("probed_utc"))
      and all(isinstance(p.get("latency_ms"), int) for p in st1["probes"]),
      json.dumps(st1)[:300])
check("t9 index freshness was recorded even without a proxy (evidence, not luck)",
      st1.get("index_date") == "20261106", json.dumps(st1.get("index_date")))

# live listener: the selector must take it and stop probing further candidates
srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
srv.bind(("127.0.0.1", 0))
srv.listen(8)
port = srv.getsockname()[1]
seen = []
stop = threading.Event()


def accept_loop():
    """Stand-in for the cache host: accepts everything, stays up until the suite is
    done with it — several selector runs (select, --print) probe it in sequence, so
    a self-closing listener would turn the last run into a false 'unreachable'."""
    srv.settimeout(1.0)
    while not stop.is_set():
        try:
            c, _ = srv.accept()
        except socket.timeout:
            continue
        except OSError:
            return
        seen.append(True)
        c.close()
    srv.close()


th = threading.Thread(target=accept_loop, daemon=True)
th.start()
live = os.path.join(td, "live.conf")
with open(live, "w", encoding="utf-8") as f:
    f.write(f"127.0.0.1:1        # dead, must be skipped\n127.0.0.1:{port}   # the cache stand-in\n"
            f"127.0.0.1:{port + 1}   # must never be probed\n")
env_live = dict(base_env)
env_live["MESHBOX_APT_CANDIDATES"] = live
r2 = run_selector([], env_live)
# one accepted connection is enough to know the probe really reached the stand-in;
# the listener itself keeps running (see accept_loop)
deadline = time.time() + 10
while not seen and time.time() < deadline:
    time.sleep(0.05)
st2 = {}
if os.path.isfile(env_live["MESHBOX_APT_STATE"]):
    with open(env_live["MESHBOX_APT_STATE"], encoding="utf-8") as f:
        st2 = json.load(f)
dropin = ""
if os.path.isfile(env_live["MESHBOX_APT_DROPIN"]):
    with open(env_live["MESHBOX_APT_DROPIN"], encoding="utf-8") as f:
        dropin = f.read()
check("t10 live candidate -> rc 0 and a real connection attempted",
      r2.returncode == 0 and seen, f"rc={r2.returncode} seen={len(seen)} err={r2.stderr[:160]}")
check("t10 drop-in names the selected proxy and the stick archives",
      f'Acquire::http::Proxy "http://127.0.0.1:{port}/";' in dropin
      and 'Dir::Cache::archives ' in dropin
      and os.path.join(td, "archives") in dropin, dropin[:260])
check("t10 drop-in keeps the apt knobs the plan asks for (no https target, no unattended)",
      'Acquire::http::Timeout "20";' in dropin and 'Acquire::Retries "2";' in dropin
      and 'Acquire::Languages "none";' in dropin and "https://" not in dropin
      and "Acquire::https" not in dropin, dropin[:260])
check("t10 F48 full probe: all three candidates probed even after the win",
      st2.get("reachable") is True and len(st2.get("probes") or []) == 3
      and st2["probes"][0]["reachable"] is False
      and st2["probes"][0]["error"] == "refused"
      and st2["probes"][1]["reachable"] is True
      and st2["probes"][1]["error"] == "no http response"
      and st2["probes"][2]["reachable"] is False
      and st2["probes"][2]["error"] == "refused", json.dumps(st2.get("probes")))
check("t10 selection is dated, so the page can show how old it is",
      isinstance(st2.get("selected_epoch"), int) and bool(st2.get("selected_utc")),
      json.dumps({k: st2.get(k) for k in ("selected_epoch", "selected_utc")}))

r3 = run_selector(["--note-index", "--cache-disk", "42000"], env_live)
st3 = {}
with open(env_live["MESHBOX_APT_STATE"], encoding="utf-8") as f:
    st3 = json.load(f)
check("t11 index date read from the InRelease Date: header",
      st3.get("index_date") == "20261106", json.dumps(st3.get("index_date")))
check("t12 extending the record keeps the selection intact",
      r3.returncode == 0 and st3.get("selected") == f"127.0.0.1:{port}"
      and st3.get("reachable") is True and st3.get("cache_free_mb") == 42000,
      json.dumps({k: st3.get(k) for k in ("selected", "reachable", "cache_free_mb")}))

before = open(env_live["MESHBOX_APT_STATE"], encoding="utf-8").read()
r4 = run_selector(["--print"], env_live)
after = open(env_live["MESHBOX_APT_STATE"], encoding="utf-8").read()
check("t13 --print probes but writes nothing",
      r4.returncode == 0 and before == after,
      f"rc={r4.returncode} changed={before != after}")

# ------------------------------------------------- t25/t26 F48: the --json mode
before = open(env_live["MESHBOX_APT_STATE"], encoding="utf-8").read()
r5 = run_selector(["--json"], env_live)
after = open(env_live["MESHBOX_APT_STATE"], encoding="utf-8").read()
j5 = {}
try:
    j5 = json.loads(r5.stdout)
except ValueError:
    pass
check("t25 F48 --json writes nothing and prints a parsable record",
      r5.returncode == 0 and before == after and isinstance(j5, dict),
      f"rc={r5.returncode} changed={before != after} out={r5.stdout[:120]}")
check("t25 --json carries probed_utc, every probe and the selection",
      j5.get("schema") == 2 and bool(j5.get("probed_utc"))
      and len(j5.get("probes") or []) == 3
      and j5.get("selected") == f"127.0.0.1:{port}", json.dumps(j5)[:220])
r6 = run_selector(["--json"], base_env)     # the all-dead list
j6 = {}
try:
    j6 = json.loads(r6.stdout)
except ValueError:
    pass
check("t26 F48 --json with nobody reachable: rc 1, selected null, classes shown",
      r6.returncode == 1 and j6.get("selected") is None
      and j6.get("reachable") is False
      and all(p.get("reachable") is False and p.get("error") == "refused"
              for p in j6.get("probes") or []), r6.stdout[:220])

# ------------------------------------------- t27 F48: HTTP roundtrip is the yard
# The apt-cacher-ng answer on the bare root is 406 — the daemon speaking IS the
# fact the drop-in leans on, so an HTTP status (any status) must count as OK.
class Only406(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(406)
        self.end_headers()

    def log_message(self, *args):
        pass


httpd = HTTPServer(("127.0.0.1", 0), Only406)
hport = httpd.server_address[1]
th2 = threading.Thread(target=httpd.serve_forever, daemon=True)
th2.start()
httpstub = os.path.join(td, "httpstub.conf")
with open(httpstub, "w", encoding="utf-8") as f:
    f.write(f"127.0.0.1:{hport}   # cache stand-in, answers 406 like acng on /\n")
env_h = dict(base_env)
env_h["MESHBOX_APT_CANDIDATES"] = httpstub
rh = run_selector(["--json"], env_h)
jh = {}
try:
    jh = json.loads(rh.stdout)
except ValueError:
    pass
check("t27 F48: a 406 from the cache root counts reachable, with measured latency",
      rh.returncode == 0 and jh.get("selected") == f"127.0.0.1:{hport}"
      and jh["probes"][0].get("reachable") is True
      and jh["probes"][0].get("http_code") == 406
      and jh["probes"][0].get("error") is None
      and isinstance(jh["probes"][0].get("latency_ms"), int), rh.stdout[:220])

# ------------------------------------------------------------- t14 drop-in file
apt_lines = [ln.strip() for ln in APT_TMPL.splitlines() if ln.strip()
             and not ln.lstrip().startswith("#")]
check("t14 shipped apt template carries no proxy address (safe default)",
      'Acquire::http::Proxy "";' in " ".join(apt_lines)
      and not re.search(r'Proxy "http://', " ".join(apt_lines)), json.dumps(apt_lines))
check("t14 shipped template keeps the archives on the stick",
      any("piupsmonitor-logs/apt-archives" in ln for ln in apt_lines),
      json.dumps(apt_lines))
check("t14 the drop-in name matches what the selector installs",
      "99-meshbox-hamcache" in SEL and os.path.basename(APT_PATH).endswith("99-meshbox-hamcache"),
      os.path.basename(APT_PATH))

# ------------------------------------------------------------------ t15 engine
check("t15 loader: missing file -> {} (the section then explains itself)",
      mn.load_apt_proxy_state(os.path.join(td, "nope.json")) == {}, "")
bad = os.path.join(td, "bad.json")
with open(bad, "w", encoding="utf-8") as f:
    f.write("{ not json")
check("t15 loader: corrupt file -> {}", mn.load_apt_proxy_state(bad) == {}, "")
with open(bad, "w", encoding="utf-8") as f:
    json.dump(["not", "a", "dict"], f)
check("t15 loader: wrong shape -> {}", mn.load_apt_proxy_state(bad) == {}, "")

html_none = mn.render_apt_source_html({}, NOW)
check("t16 no record -> the page says the selector never ran (no silent hole)",
      "meshbox-apt-proxy-select.sh" in html_none and "class=\"none\"" in html_none,
      html_none[:160])

OK_ST = {"schema": 2, "selected": "203.0.113.30:3142", "host": "203.0.113.30",
         "port": 3142, "selected_epoch": int((NOW - timedelta(hours=3)).timestamp()),
         "selected_utc": "2026-12-06T01:00:00Z", "reachable": True,
         "cache_host": "cache host", "cache_free_mb": 42000,
         "index_date": "20261206", "probed_utc": "2026-12-06T01:00:00Z",
         "probe_timeout_s": 3,
         "probes": [{"host": "198.51.100.30", "port": 3142, "reachable": False,
                     "latency_ms": 3000, "http_code": None, "error": "timeout"},
                    {"host": "203.0.113.30", "port": 3142, "reachable": True,
                     "latency_ms": 31, "http_code": 406, "error": None}]}
# Which machine is behind an address is box identity, so the engine ships an empty map
# and the box fills it in box-config.json ("apt_source_names"). The suite checks both
# halves: nothing published, and the name actually appearing when a box supplies it.
check("t17 no machine names are baked into the engine (identity stays on the box)",
      mn.APT_SOURCE_NAMES == {}, json.dumps(mn.APT_SOURCE_NAMES))
mn.APT_SOURCE_NAMES = {"203.0.113.30": "cache host via uplink node",
                       "198.51.100.30": "cache host, LAN"}
html_ok = mn.render_apt_source_html(OK_ST, NOW)
check("t17 ok record shows the address, names the machine behind it and dates the choice",
      "203.0.113.30:3142" in html_ok and "cache host via uplink node" in html_ok
      and "3 h" in html_ok, html_ok[:400])
check("t17 fresh index is reported without shouting (only the NOK probe is red)",
      "0 d old" in html_ok and "#c33" not in html_ok.split("Candidates")[0]
      and "NOK (timeout 3.0 s)" in html_ok, html_ok[:300])
check("t17 cache disk shown when the window recorded it",
      "41.0 GB" in html_ok, html_ok[:400])
check("t17 every candidate shows OK + ms or NOK + cause (F48 replaced 'timeout')",
      "198.51.100.30:3142 NOK (timeout 3.0 s)" in html_ok
      and "203.0.113.30:3142 OK 31 ms" in html_ok, html_ok[-400:])
check("t17 F48: the age of the probe facts rides along (probed ... ago)",
      ">Probed</th><td>3 h 00 m ago" in html_ok, html_ok[-400:])
check("t17 no button without the candidate file (raspi-sdr stays button-free)",
      "apt-probe-btn" not in html_ok, "")
check("t17 schema-1 records keep the old 'not probed' until a schema-2 run lands",
      "not probed" in mn.render_apt_source_html(
          dict(OK_ST, probes=[{"host": "203.0.113.31", "port": 3142,
                               "reachable": None}]), NOW),
      "")

DEAD_ST = dict(OK_ST, reachable=False, selected_epoch=None,
               selected_utc=None, index_date="20261106")
html_dead = mn.render_apt_source_html(DEAD_ST, NOW)
check("t18 unreachable shouts and names the address still configured",
      "no candidate reachable" in html_dead and "#c33" in html_dead
      and "203.0.113.30:3142 stays configured" in html_dead, html_dead[:300])
check("t18 an index older than the warn threshold shouts too",
      re.search(r'<b style="color:#c33">30 d old</b>', html_dead) is None
      and mn.render_apt_source_html(dict(OK_ST, index_date="20261001"), NOW).count("#c33") >= 1,
      mn.render_apt_source_html(dict(OK_ST, index_date="20261001"), NOW)[:300])

check("t19 index age: compact stamp, dash spelling, junk and nonsense months",
      mn.apt_index_age_days("20261106", NOW) == 30
      and mn.apt_index_age_days("2026-11-06", NOW) == 30
      and mn.apt_index_age_days(None, NOW) is None
      and mn.apt_index_age_days("gestern", NOW) is None
      and mn.apt_index_age_days("20261399", NOW) is None, "")
check("t19 warn threshold is 40 days, and the tag uses the same number",
      mn.APT_INDEX_WARN_DAYS == 40
      and mn.apt_source_tag({"reachable": True, "index_date": "20261106"}, NOW) is None
      and "apt index" in (mn.apt_source_tag({"reachable": True,
                                             "index_date": "20261001"}, NOW) or ""),
      str(mn.apt_index_age_days("20261106", NOW)))

_page_no = [0]


def page_with(**kw):
    """write_html() writes the page to HTML_OUT and returns nothing (same helper the
    F39 suite uses) — so the page checks have to point HTML_OUT into the temp dir."""
    _page_no[0] += 1
    path = os.path.join(td, f"page-{_page_no[0]}.html")
    old = mn.HTML_OUT
    mn.HTML_OUT = path
    try:
        mn.write_html(rows=[], now_utc=NOW, nodes_ever={}, **kw)
        return open(path, encoding="utf-8").read()
    finally:
        mn.HTML_OUT = old


page_ok = page_with(apt_st=OK_ST)
check("t20 page: the section appears with a record and is off when the engine has none",
      "<h3>Package source</h3>" in page_ok
      and "<h3>Package source</h3>" not in page_with(apt_st=None), page_ok[:120])
page_empty = page_with(apt_st={})
check("t20 page: an empty record still renders the hint (visible mechanism)",
      "<h3>Package source</h3>" in page_empty and "no package-source record" in page_empty,
      page_empty[page_empty.find("Package source"):][:200])

check("t21 ok-line tag is quiet while the source works",
      mn.apt_source_tag(OK_ST, NOW) is None, str(mn.apt_source_tag(OK_ST, NOW)))
tag_dead = mn.apt_source_tag(DEAD_ST, NOW) or ""
check("t21 ok-line tag reports the unreachable source and the stale index",
      tag_dead.startswith("apt ") and "package source unreachable" in tag_dead
      and "kept 203.0.113.30:3142" in tag_dead, tag_dead)
check("t21 no record at all keeps the ok-line silent (box may not use F41 yet)",
      mn.apt_source_tag({}, NOW) is None, "")

# ------------------------------------- t28/t29 F48: manual probe line + cron tag
MANUAL_ST = {"schema": 2, "probed_utc": "2026-12-06T03:30:00Z", "probe_timeout_s": 3,
             "probes": [{"host": "198.51.100.30", "port": 3142, "reachable": True,
                         "latency_ms": 4, "http_code": 406, "error": None},
                        {"host": "203.0.113.30", "port": 3142, "reachable": False,
                         "latency_ms": 3000, "http_code": None, "error": "timeout"}]}
candtmp = os.path.join(td, "cands-for-button.conf")
with open(candtmp, "w", encoding="utf-8") as f:
    f.write("198.51.100.30:3142\n")
html_m = mn.render_apt_source_html(OK_ST, NOW, manual=MANUAL_ST, candidates_file=candtmp)
check("t28 the manual probe is its own line, apart from the selection book",
      "Manual probe" in html_m and "2026-12-06T03:30:00Z (30 m 00 s ago)" in html_m,
      html_m[-500:])
check("t28 both verdict spellings render (OK ms green, NOK timeout red)",
      "198.51.100.30:3142 OK 4 ms" in html_m
      and "203.0.113.30:3142 NOK (timeout 3.0 s)" in html_m, html_m[-500:])
check("t28 the button and its JS appear only where candidates exist",
      'id="apt-probe-btn"' in html_m and "fetch('/apt-probe'" in html_m
      and 'id="apt-probe-btn"' not in mn.render_apt_source_html(
          OK_ST, NOW, manual=MANUAL_ST,
          candidates_file=os.path.join(td, "no-such-candidates.conf")), "")
check("t28 no manual probe yet is said out loud, not hidden",
      "Manual probe</th><td>none yet" in mn.render_apt_source_html(OK_ST, NOW), "")
_seen = os.path.join(td, ".apt-probe-manual-seen")
old_seen = mn.APT_MANUAL_SEEN_FILE
mn.APT_MANUAL_SEEN_FILE = _seen
try:
    tag_m = mn.apt_manual_probe_tag(MANUAL_ST)
    check("t29 the manual-probe cron tag fires exactly once per probed_utc",
          tag_m is not None and tag_m.startswith("apt-probe manual 2026-12-06T03:30:00Z")
          and "NOK (timeout)" in tag_m
          and mn.apt_manual_probe_tag(MANUAL_ST) is None
          and mn.apt_manual_probe_tag(
              dict(MANUAL_ST, probed_utc="2026-12-06T04:30:00Z")) is not None,
          str(tag_m))
    check("t29 no probes, no tag (a half-written sidecar stays silent)",
          mn.apt_manual_probe_tag({}) is None
          and mn.apt_manual_probe_tag({"probed_utc": "x"}) is None, "")
finally:
    mn.APT_MANUAL_SEEN_FILE = old_seen

# ------------------------------------------------- t30 F48: the button is powerless
# The plan's hard line: the web path may probe, nothing else. Same forensic
# approach as F37 scanning for poweroff/halt: grep the artifacts for what they
# must never contain.
probe_code = code_only(PROBE)
power = []
for n, line in enumerate(probe_code.splitlines(), 1):
    if re.search(r"apt-get|Acquire::http::Proxy|99-meshbox-hamcache|/etc/apt", line):
        power.append(f"meshbox-apt-probe.py:{n}: {line.strip()[:70]}")
for n, line in enumerate(code_only(UNIT).splitlines(), 1):
    if re.search(r"apt-get|Acquire::http::Proxy|99-meshbox-hamcache|/etc/apt", line):
        power.append(f"meshbox-apt-probe.service:{n}: {line.strip()[:70]}")
check("t30 the probe service never writes apt config and never runs apt",
      not power, " | ".join(power[:5]))
check("t30 unit is non-root and sandboxed (DynamicUser, private /run/meshbox)",
      "DynamicUser=yes" in UNIT and "User=root" not in UNIT
      and "RuntimeDirectory=meshbox" in UNIT and "ProtectSystem=strict" in UNIT, "")
check("t30 single-flight + 60 s cooldown are in the service",
      "acquire(blocking=False)" in probe_code
      and re.search(r'MIN_GAP_S.*"60"', probe_code) is not None
      and "429" in probe_code and "409" in probe_code, "")
check("t30 the /apt-probe route exists with a roomy timeout — on the admin listener (F50)",
      "location = /apt-probe" in ADMIN_NGINX and "127.0.0.1:8091" in ADMIN_NGINX
      and "proxy_read_timeout 15s" in ADMIN_NGINX
      # F50: the public :80 server must not carry the route at all
      and "location = /apt-probe" not in NGINX, "")
check("t30 the engine still never probes: it only reads the two JSON files",
      "create_connection" not in open(ENGINE, encoding="utf-8").read()
      and 'load_apt_manual_probe()' in open(ENGINE, encoding="utf-8").read(), "")

# ------------------------------------------ t31 F48: the service, live and refused
sock_free = socket.socket()
sock_free.bind(("127.0.0.1", 0))
probe_port = sock_free.getsockname()[1]
sock_free.close()
sidecar = os.path.join(td, "probe-sidecar.json")
env_p = dict(os.environ)
env_p.update({"MESHBOX_APT_PROBE_SELECTOR": SEL_PATH,
              "MESHBOX_APT_PROBE_FILE": sidecar,
              "MESHBOX_APT_PROBE_STAMP": os.path.join(td, ".probe-last"),
              "MESHBOX_APT_CANDIDATES": httpstub,
              "MESHBOX_APT_STATE": os.path.join(td, "never-touched.json"),
              "MESHBOX_APT_DROPIN": os.path.join(td, "never-touched-dropin"),
              "MESHBOX_APT_LISTS": lists,
              "MESHBOX_APT_PROBE_TIMEOUT": "2"})
svc = subprocess.Popen([sys.executable, PROBE_PATH, "127.0.0.1", str(probe_port)],
                       env=env_p, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
try:
    def post_probe():
        req = urllib.request.Request(f"http://127.0.0.1:{probe_port}/apt-probe",
                                     method="POST", data=b"")
        try:
            with urllib.request.urlopen(req, timeout=25) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{probe_port}/",
                                        timeout=2) as resp:
                if resp.status == 200:
                    break
        except OSError:
            time.sleep(0.2)
    st_live, obj_live = post_probe()
    st_2nd, obj_2nd = post_probe()
    check("t31 live service: POST /apt-probe probes and answers with the record",
          st_live == 200 and obj_live.get("schema") == 2
          and obj_live["probes"][0]["reachable"] is True
          and obj_live["probes"][0]["http_code"] == 406,
          f"st={st_live} obj={json.dumps(obj_live)[:160]}")
    check("t31 the sidecar lands where the engine reads it",
          os.path.isfile(sidecar)
          and json.load(open(sidecar, encoding="utf-8")).get("probed_utc")
          == obj_live.get("probed_utc"), "")
    check("t31 the second press inside the cooldown is refused (429)",
          st_2nd == 429 and obj_2nd.get("skipped") is True,
          f"st={st_2nd} obj={json.dumps(obj_2nd)[:120]}")
    check("t31 a dry run means dry: the service touched neither apt files",
          not os.path.exists(env_p["MESHBOX_APT_STATE"])
          and not os.path.exists(env_p["MESHBOX_APT_DROPIN"]), "")
finally:
    svc.terminate()
    try:
        svc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        svc.kill()

# -------------------------------------------------------------------- t22/t23
# Scope note: this scans deploy/ plus the two box-side scripts. Plan documents
# (FEATURES.md, the F41 plan itself) may quote `ip route add' as the thing we do NOT
# do — an example in prose is not a mechanism, so the prose stays out of the scan.
scan = ["mesh-neighbors.py", "mesh-time-sync.py"]
targets = [os.path.join(DEPLOY, f) for f in os.listdir(DEPLOY)]
targets += [p for p in scan if os.path.isfile(p)]
route_hits = []
for path in targets:
    try:
        text = open(path, encoding="utf-8", errors="replace").read()
    except OSError:
        continue
    for n, line in enumerate(text.splitlines(), 1):
        if re.search(r"ip route add|nmcli connection add|Add a route|auto 44\.|iface .*44\.",
                     line):
            route_hits.append(f"{path}:{n}: {line.strip()[:60]}")
check("t22 nothing in the F41 chain (deploy/ + engine + time-sync) makes the box a router",
      not route_hits, " | ".join(route_hits[:5]))

unatt = []
for path in targets:
    try:
        text = open(path, encoding="utf-8", errors="replace").read()
    except OSError:
        continue
    for n, line in enumerate(text.splitlines(), 1):
        if "unattended-upgrades" in line.lower() or "APT::Periodic" in line:
            unatt.append(f"{path}:{n}: {line.strip()[:60]}")
check("t23 no unattended-upgrades, no APT::Periodic (the window stays the only trigger)",
      not unatt, " | ".join(unatt[:5]))
F41_ARTIFACTS = [p for p in (CAND_PATH, CACHE_PATH, NFT_PATH, SEL_PATH, APT_PATH)]
https_hits = []
for path in F41_ARTIFACTS:
    text = open(path, encoding="utf-8", errors="replace").read()
    for n, line in enumerate(code_only(text).splitlines(), 1):
        if "https://" in line or "Acquire::https" in line:
            https_hits.append(f"{path}:{n}: {line.strip()[:70]}")
check("t23 no https target in the apt chain (plain http, signatures do the work)",
      not https_hits, " | ".join(https_hits[:5]))

# ------------------------------------------------------------------ t24 privacy
# The repo is public, so it carries the mechanism and never the station: no site
# addressing (our LAN in 192.168/16, our Hamnet hosts in 44.x), no real MAC, no
# machine name. Allowed: the RFC 5737 documentation ranges used as examples,
# loopback/wildcard, other RFC 1918 test nets, and the *aggregate* Hamnet prefixes
# (44/9, 44.128/10, and the 44/8 discussion) — those are public facts about AMPRnet,
# not our addressing. Anything 44 with a /17 or longer mask would be a station.
ROOT = os.path.dirname(HERE)          # repo root (tests/ sits inside it)
SKIP_EXT = (".png", ".jpg", ".JPG", ".pdf", ".odg", ".odt", ".ods", ".pyc")


def suspect_ip(ip):
    """True for site addressing: 192.168/16 (our LAN plan) or a 44.x host/slash that
    is more specific than the public aggregates."""
    if ip.startswith("192.168."):
        return True
    if ip.startswith("44."):
        if "/" not in ip:
            return True
        try:
            return int(ip.split("/")[1]) > 16
        except ValueError:
            return True
    return False


ip_bad, mac_bad = [], []
for dirpath, dirnames, filenames in os.walk(ROOT):
    dirnames[:] = [d for d in dirnames if d not in (".git", "__pycache__", ".venv")]
    for name in filenames:
        if name.endswith(SKIP_EXT):
            continue
        path = os.path.join(dirpath, name)
        try:
            text = open(path, encoding="utf-8").read()
        except (OSError, UnicodeDecodeError):
            continue
        for n, line in enumerate(text.splitlines(), 1):
            for ip in re.findall(r"\b\d{1,3}(?:\.\d{1,3}){3}(?:/\d{1,2})?\b", line):
                if suspect_ip(ip):
                    ip_bad.append(f"{path}:{n}: {ip}")
            for mac in re.findall(r"\b(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}\b", line):
                octets = mac.lower().split(":")
                if octets[0] == "02" or (octets[:3] == ["44", "1b", "f6"]
                                         and octets[3] == "00" and octets[4] == "00"):
                    continue
                mac_bad.append(f"{path}:{n}: {mac}")
check("t24 no site addressing in the repo (no 192.168/16, no 44.x host addresses)",
      not ip_bad, " | ".join(ip_bad[:6]))
check("t24 no real MAC (only locally administered 02:.. or the synthetic ESP32 example)",
      not mac_bad, " | ".join(mac_bad[:6]))

stop.set()
th.join(timeout=5)
httpd.shutdown()
th2.join(timeout=5)

print(f"\nF41: {len(PASS)} checks passed")
