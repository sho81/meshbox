#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""F35 regression suite — automatic node names from the map lookup.

Engine side: load_names() priority chain
  map auto names (mesh-names-auto.json) < mesh-node-names.json < box-config node_names

  t1 auto-only map fills previously nameless nodes
  t2 manual mesh-node-names.json wins over auto
  t3 box-config node_names wins over both
  t4 missing auto map is silent (normal before the first lookup run)
  t5 corrupt auto map -> warning, chain continues
  t6 keys normalized to upper case at every layer
  t7 merged table renders the auto name (with link marker through F31)

Run:  python3 test-f35.py [engine-path]
Defaults resolve for both the repo root and the flat staging layout.
"""
import importlib.util
import json
import os
import sys
import tempfile
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))


def _find(name):
    for cand in (os.path.join(HERE, name), os.path.join(os.path.dirname(HERE), name)):
        if os.path.isfile(cand):
            return cand
    raise SystemExit(f"{name} not found next to this suite")


ENGINE = sys.argv[1] if len(sys.argv) > 1 else _find("mesh-neighbors.py")
spec = importlib.util.spec_from_file_location("mn", ENGINE)
mn = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mn)

NOW = datetime(2026, 11, 28, 12, 0, 0, tzinfo=timezone.utc)
PASS = []
FAILS = []
LOGS = []
mn.log = lambda msg: LOGS.append(msg)


def check(name, cond, info=""):
    if cond:
        PASS.append(name)
    else:
        print(f"FAIL {name} {info}")
        FAILS.append(name)


def setup(td, auto=None, manual=None, box=None):
    def w(path, obj):
        if obj is None:
            try:
                os.remove(path)
            except OSError:
                pass
            return
        with open(path, "w", encoding="utf-8") as f:
            json.dump(obj, f)
    ap = os.path.join(td, "mesh-names-auto.json")
    mp = os.path.join(td, "mesh-node-names.json")
    w(ap, auto)
    w(mp, manual)
    mn.AUTO_NAMES_FILE = ap
    mn.NAMES_FILE = mp
    mn._BOX_NAMES = box or {}


K1, K2, K3 = "AABB0011", "CCDD0022", "EEFF0033"
with tempfile.TemporaryDirectory() as td:
    # t1 auto only
    setup(td, auto={K1: "Auto Node"})
    n = mn.load_names()
    check("t1 auto names fill the gap", n == {K1: "Auto Node"}, str(n))

    # t2 manual wins
    setup(td, auto={K1: "Auto Node"}, manual={K1: "Manual Node", K2: "Manual Only"})
    n = mn.load_names()
    check("t2 mesh-node-names.json wins over auto",
          n[K1] == "Manual Node" and n[K2] == "Manual Only", str(n))

    # t3 box-config wins over both
    setup(td, auto={K1: "A"}, manual={K1: "M", K2: "M2"}, box={K1: "Box"})
    n = mn.load_names()
    check("t3 box node_names wins over manual and auto", n[K1] == "Box", str(n))

    # t4 missing auto map: silent
    LOGS.clear()
    setup(td, auto=None, manual={K2: "M2"})
    n = mn.load_names()
    check("t4 missing auto map -> silent, rest intact",
          n == {K2: "M2"} and not any("auto name map" in m for m in LOGS), str(LOGS))

    # t5 corrupt auto map: warning + continue
    LOGS.clear()
    setup(td, auto={K1: "A"})
    open(mn.AUTO_NAMES_FILE, "w").write("{not json")
    n = mn.load_names()
    check("t5 corrupt auto map -> warning, no auto entries leak in",
          n == {} and any("auto name map" in m for m in LOGS), str(LOGS))

    # t6 case normalization on every layer
    setup(td, auto={"aabb0011": "a"}, manual={"ccdd0022": "m"}, box={"eeff0033": "b"})
    n = mn.load_names()
    check("t6 all layers upper-case keys", n == {K1: "a", K2: "m", K3: "b"}, str(n))

    # t7 table integration: auto name + F31 link marker
    setup(td, auto={K1: "Auto Node"})
    mn.names = mn.load_names()
    FULLK = "aabb0011" + "0" * 56
    mn.KEY_MAP = {K1: FULLK}
    state = {K1: {"first": "x", "last": NOW.strftime("%Y-%m-%d %H:%M:%S UTC"),
                  "best_db": -9.0, "worst_db": -9.0, "sightings": 7}}
    table = mn.build_merged_table([], state, NOW)
    check("t7 auto name rendered + linked (full key known)",
          ">Auto Node<" in table and "?public_key=" + FULLK in table,
          table[:400])

print(f"F35 {len(PASS)} checks passed")

# A printed FAIL has to make the build red, not only the log.
import sys as _sys
_sys.exit(1 if FAILS else 0)
