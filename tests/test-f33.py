#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""F33 regression suite — gzipped full-list snapshots in mesh-keymap.

  t1  happy path (gzipped reply): snapshot file appears with dated name,
      keys file updated, status OK carries snapshot name+bytes, snapshot
      decompresses to the exact payload
  t2  truncated gzip -> FAIL: no snapshot, no .part leftover, keys untouched
  t3  corrupt gzip (bit flip) -> FAIL, previous snapshot + keys preserved
  t4  empty array (0 nodes) -> FAIL, everything preserved
  t5  plain (uncompressed) reply: snapshot stored uniformly as valid gzip
  t6  prune keeps the two newest dated snapshots
  t7  snapshot_name format + chronological sort order

Run:  python3 test-f33.py [keymap-path]
Defaults resolve for both the repo root and the flat staging layout.
"""
import gzip
import http.server
import importlib.util
import json
import os
import re
import sys
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))


def _find(name):
    for cand in (os.path.join(HERE, name), os.path.join(os.path.dirname(HERE), name)):
        if os.path.isfile(cand):
            return cand
    raise SystemExit(f"{name} not found next to this suite")


KEYMAP = sys.argv[1] if len(sys.argv) > 1 else _find("mesh-keymap.py")
spec = importlib.util.spec_from_file_location("mk", KEYMAP)
mk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mk)

PASS = []
FAILS = []


def check(name, cond, info=""):
    if cond:
        PASS.append(name)
    else:
        print(f"FAIL {name} {info}")
        FAILS.append(name)


# --- payload fixtures ---------------------------------------------------------
MATCH = "73C1F5D1"
FULL = MATCH + "0" * 56
nodes = [{"public_key": FULL, "name": "n0", "adv_name": "  Auto Node Zero  "},
         {"public_key": "AB" + "1" * 62, "name": "n1", "adv_name": "Auto One"},
         {"public_key": "CD" + "2" * 62, "name": "n2"}]
PAYLOAD = json.dumps(nodes).encode()
GZ = gzip.compress(PAYLOAD)
TRUNC = GZ[:len(GZ) // 2]
CORRUPT = bytearray(GZ)
CORRUPT[len(GZ) // 2] ^= 0xFF
EMPTY = gzip.compress(b"[]")


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        body, enc = {"/gzip": (GZ, "gzip"), "/trunc": (TRUNC, "gzip"),
                     "/badcrc": (bytes(CORRUPT), "gzip"), "/empty": (EMPTY, "gzip"),
                     "/plain": (PAYLOAD, None)}[self.path]
        self.send_response(200)
        if enc:
            self.send_header("Content-Encoding", enc)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()


def run(path, td):
    mk.MAP_URL = f"http://127.0.0.1:{port}{path}"
    argv = sys.argv
    sys.argv = ["mesh-keymap.py", "--state-dir", td]
    try:
        return mk.main()
    finally:
        sys.argv = argv


def prep(td):
    with open(os.path.join(td, mk.NODES_EVER_FILE), "w") as f:
        json.dump({FULL: {"first": "x"}}, f)


def snaps(td):
    return sorted(n for n in os.listdir(td)
                  if n.startswith(mk.SNAPSHOT_PREFIX) and n.endswith(mk.SNAPSHOT_SUFFIX))


def status(td):
    with open(os.path.join(td, mk.STATUS_FILE)) as f:
        return json.load(f)


def keys(td):
    with open(os.path.join(td, mk.KEYS_FILE)) as f:
        return json.load(f)


# --- t1 happy path -------------------------------------------------------------
with tempfile.TemporaryDirectory() as td:
    prep(td)
    rc = run("/gzip", td)
    sn = snaps(td)
    check("t1 rc=0, one dated snapshot",
          rc == 0 and len(sn) == 1 and re.fullmatch(r"keymap-snapshot-\d{8}-\d{4}\.json\.gz", sn[0]),
          str(sn))
    check("t1 keys updated", keys(td) == {MATCH: FULL.lower()}, str(keys(td)))
    auto = json.load(open(os.path.join(td, mk.AUTO_NAMES_FILE)))
    check("t1 F35 auto-name map: matched prefix only, adv_name stripped",
          auto == {MATCH: "Auto Node Zero"}, str(auto))
    st = status(td)
    check("t1 status OK carries snapshot + bytes",
          st["result"] == "OK" and st.get("snapshot") == sn[0]
          and st.get("snapshot_bytes") == os.path.getsize(os.path.join(td, sn[0]))
          and "snapshot" in st["detail"])
    with open(os.path.join(td, sn[0]), "rb") as f:
        check("t1 snapshot decompresses to exact payload", gzip.decompress(f.read()) == PAYLOAD)
    check("t1 no .part leftover", not any(n.endswith(".part") for n in os.listdir(td)))

# --- t2 truncated gzip ----------------------------------------------------------
with tempfile.TemporaryDirectory() as td:
    prep(td)
    with open(os.path.join(td, mk.KEYS_FILE), "w") as f:
        json.dump({"OLDKEY": "keep"}, f)
    rc = run("/trunc", td)
    check("t2 truncated -> rc=1, FAIL status", rc == 1 and status(td)["result"] == "FAIL")
    check("t2 no snapshot, no keys overwrite, no .part",
          snaps(td) == [] and keys(td) == {"OLDKEY": "keep"}
          and not any(n.endswith(".part") for n in os.listdir(td)))

# --- t3 corrupt gzip preserves everything ---------------------------------------
with tempfile.TemporaryDirectory() as td:
    prep(td)
    good = os.path.join(td, "keymap-snapshot-20260101-0000.json.gz")
    with open(good, "wb") as f:
        f.write(GZ)
    with open(os.path.join(td, mk.KEYS_FILE), "w") as f:
        json.dump({"OLDKEY": "keep"}, f)
    rc = run("/badcrc", td)
    check("t3 corrupt gzip -> FAIL, old snapshot+keys intact",
          rc == 1 and snaps(td) == ["keymap-snapshot-20260101-0000.json.gz"]
          and keys(td) == {"OLDKEY": "keep"} and status(td)["result"] == "FAIL")

# --- t4 zero nodes ---------------------------------------------------------------
with tempfile.TemporaryDirectory() as td:
    prep(td)
    rc = run("/empty", td)
    check("t4 empty array -> FAIL, no snapshot",
          rc == 1 and snaps(td) == [] and "no nodes" in status(td)["detail"])

# --- t5 plain reply stored as gzip ------------------------------------------------
with tempfile.TemporaryDirectory() as td:
    prep(td)
    rc = run("/plain", td)
    sn = snaps(td)
    ok = rc == 0 and len(sn) == 1
    if ok:
        with open(os.path.join(td, sn[0]), "rb") as f:
            ok = gzip.decompress(f.read()) == PAYLOAD
    check("t5 uncompressed reply -> valid gzipped snapshot", ok)

# --- t6 prune keeps two newest ----------------------------------------------------
with tempfile.TemporaryDirectory() as td:
    prep(td)
    for d in ("20260101-0000", "20260102-0000", "20260103-0000"):
        open(os.path.join(td, f"keymap-snapshot-{d}.json.gz"), "wb").write(GZ)
    rc = run("/gzip", td)
    sn = snaps(td)
    check("t6 three old + one new -> two newest kept",
          rc == 0 and len(sn) == 2 and sn[0] == "keymap-snapshot-20260103-0000.json.gz"
          and sn[1] == sn[-1] and sn[1] > sn[0], str(sn))

# --- t7 name format/sort -------------------------------------------------------------
check("t7 snapshot_name format",
      re.fullmatch(r"keymap-snapshot-\d{8}-\d{4}\.json\.gz", mk.snapshot_name(0)))
check("t7b chronological sort of names",
      sorted(["keymap-snapshot-20261127-2359.json.gz", "keymap-snapshot-20261128-0001.json.gz"])
      == ["keymap-snapshot-20261127-2359.json.gz", "keymap-snapshot-20261128-0001.json.gz"])

srv.shutdown()
print(f"F33 {len(PASS)} checks passed")

# A printed FAIL has to make the build red, not only the log.
import sys as _sys
_sys.exit(1 if FAILS else 0)
