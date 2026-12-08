#!/usr/bin/python3
# SPDX-License-Identifier: MIT
"""meshbox-apt-probe — manual package-source probe for the dashboard (F48).

A tiny HTTP service bound to loopback only; nginx/lighttpd proxy POST /apt-probe
to it, so the Package-source block can carry a "Probe candidates now" button.
It runs the F41 selector in its DRY mode (`--json'): every candidate is
probed (TCP + HTTP roundtrip), nothing else happens.

Deliberately powerless (plan F48 Festlegung 6): this service never writes the
apt drop-in, never runs apt, never downloads an index. That stays the job of a
root window run. So the unit can run non-root (DynamicUser), and test-f41.py
t30 scans this file for exactly the words it must NOT contain.

Endpoints:
    GET  /           -> {"ok": true, "now_utc": "..."}          (health check)
    POST /apt-probe  -> the selector's --json object
                        {"probed_utc": "...", "probes": [ ... ], ...}
                       409 while a probe is still running (single-flight),
                       429 inside MIN_GAP_S of the last accepted press
                       (cooldown — the cache host's nft rate rule is not here
                       to be exercised by a curious visitor).

Every accepted press is logged to stderr -> journal (audit: who checked the
radio path and when):
    journalctl -u meshbox-apt-probe

The result is also written to MANUAL_FILE (/run/meshbox/apt-probe-manual.json)
so the engine's cron run can show it on the page and tag the cron log once per
new probed_utc. Kept apart from apt-proxy.json on purpose: the window run is
the authoritative selection record; a Sunday probe must not rewrite that book.

Stdlib only; needs no root, no venv.
"""
import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8091    # 8090 is mesh-time-sync (F13/F24/F31)

# Paths are env-overridable (same rule as the selector's): test-f41.py t31 runs
# this real service against the real selector inside a temp dir, without root.
SELECTOR = os.environ.get("MESHBOX_APT_PROBE_SELECTOR",
                          "/usr/local/bin/meshbox-apt-proxy-select.sh")
MANUAL_FILE = os.environ.get("MESHBOX_APT_PROBE_FILE",
                             "/run/meshbox/apt-probe-manual.json")
STAMP = os.environ.get("MESHBOX_APT_PROBE_STAMP",
                       "/run/meshbox/.apt-probe-last")   # mtime = last accepted press
MIN_GAP_S = int(os.environ.get("MESHBOX_APT_PROBE_MIN_GAP_S", "60"))  # cooldown
RUN_TIMEOUT_S = 30                                   # 2 candidates x 3 s + slack


def probe_once():
    """Run the selector's dry --json mode. Returns (obj, rc, err_tail).

    rc 0 = selected, rc 1 = nobody reachable: both answered, both are real
    probe results. rc 2 = broken candidate list etc. (surfaced as an error).
    """
    res = subprocess.run(["bash", SELECTOR, "--json"],
                         capture_output=True, text=True, timeout=RUN_TIMEOUT_S)
    obj = None
    try:
        obj = json.loads(res.stdout)
    except ValueError:
        pass
    if not isinstance(obj, dict):
        obj = None
    return obj, res.returncode, (res.stderr or "").strip()


def write_manual(obj):
    """Atomically publish the probe result for the engine (tmp + rename)."""
    os.makedirs(os.path.dirname(MANUAL_FILE), exist_ok=True)
    tmp = MANUAL_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=2, sort_keys=True)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, MANUAL_FILE)


RUN_LOCK = threading.Lock()    # single-flight guard (F31 pattern)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n"
                         % (datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
                            fmt % args))

    def _admin_id(self):
        """F50: WHO was allowed to reach this service. X-Admin-DN /
        X-Admin-Serial are set by nginx on the mTLS admin listener (:8443) after
        the client certificate has been verified against our CA — the public :80
        server has no route to this port, so the header cannot be forged from
        outside. A request without it comes from the box itself (self-test)."""
        dn = (self.headers.get("X-Admin-DN") or "").strip()
        serial = (self.headers.get("X-Admin-Serial") or "").strip()
        if not dn:
            return "admin=local"
        return 'admin="%s" serial=%s' % (dn, serial or "-")

    def log_request(self, code="-", size="-"):
        # F50 audit: the identity of the verified certificate holder is part of
        # every access line of a write service.
        self.log_message('"%s" %s %s %s', self.requestline or "-", code, size,
                         self._admin_id())

    def _json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/":
            self._json(200, {"ok": True,
                             "now_utc": datetime.now(timezone.utc)
                                          .isoformat(timespec="seconds")})
        else:
            self._json(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        if self.path != "/apt-probe":
            return self._json(404, {"ok": False, "error": "not found"})
        # single-flight: the probe runs synchronously inside this request, so a
        # second click while it runs gets a refusal, never a queued duplicate.
        if not RUN_LOCK.acquire(blocking=False):
            return self._json(409, {"ok": False, "skipped": True,
                                    "reason": "probe already running"})
        try:
            try:
                last = os.path.getmtime(STAMP)
            except OSError:
                last = 0.0
            gap = time.time() - last
            if gap < MIN_GAP_S:
                why = "last probe %d s ago (min %d s)" % (int(gap), MIN_GAP_S)
                sys.stderr.write("apt-probe: skipped (%s)\n" % why)
                return self._json(429, {"ok": False, "skipped": True, "reason": why})
            try:
                open(STAMP, "a").close()
                obj, rc, err = probe_once()
            except subprocess.TimeoutExpired:
                sys.stderr.write("apt-probe: selector run exceeded %d s\n"
                                 % RUN_TIMEOUT_S)
                return self._json(500, {"ok": False,
                                        "error": "probe run exceeded %d s"
                                                 % RUN_TIMEOUT_S})
            except OSError as e:
                sys.stderr.write("apt-probe: cannot run %s: %s\n" % (SELECTOR, e))
                return self._json(500, {"ok": False,
                                        "error": "probe run failed: %s" % e})
            if obj is None:
                sys.stderr.write("apt-probe: selector rc %d, no JSON "
                                 "(%s)\n" % (rc, err[:200]))
                return self._json(500, {"ok": False,
                                        "error": err[:200] or "selector rc %d" % rc})
            try:
                write_manual(obj)
            except OSError as e:
                sys.stderr.write("apt-probe: %s write failed: %s\n"
                                 % (MANUAL_FILE, e))
            marks = ", ".join("%s:%s %s" % (p.get("host"), p.get("port"),
                                            ("ok %s ms" % p.get("latency_ms"))
                                            if p.get("reachable")
                                            else "NOK (%s)" % p.get("error"))
                              for p in obj.get("probes") or [] if isinstance(p, dict))
            sys.stderr.write("apt-probe manual: %s (rc %d) — %s\n"
                             % (obj.get("probed_utc"), rc, marks or "no probes"))
            return self._json(200, obj)
        finally:
            RUN_LOCK.release()


def main():
    host = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_HOST
    port = int(sys.argv[2]) if len(sys.argv) > 2 else DEFAULT_PORT
    ThreadingHTTPServer((host, port), Handler).serve_forever()


if __name__ == "__main__":
    main()
