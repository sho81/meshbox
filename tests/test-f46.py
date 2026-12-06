#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""F46 regression suite — "Last SNR" semantics + separate stair/value columns.

User spec 2026-12-06: the merged table's SNR column should be named for what
it shows and should fill every row (SNR of the most recent sighting, new
state field "snr_db"); the stair must align vertically, so bar and number go
into separate cells; and both neighbor tables need identical column positions
(shared COLGROUP, MeshCom gains an empty Node column and "Last seen" header).

  t1   version bump: MESHBOX_VERSION minor >= 46
  t2   update_nodes_ever writes snr_db on create AND overwrites on re-sighting
  t3   update_meshcom_ever same, incl. gw + same-event re-serve + no-regress
  t4   merged table: headers SNR + Last SNR (dB) in that order
  t5   merged live row: full-colour bar cell + full-colour value cell
  t6   merged history row: dim value cell titled by seen ISO, bar dim too
  t7   pre-F46 state entry (no snr_db): empty bar cell + plain '-'
  t8   meshcom: live from fresh_db wins; else dim snr_db; both tables colgroup
  t9   shared COLGROUP: same widths, 8 cols, appears in both table builders
  t10  meshcom row shape: 8 cells, empty Node cell right after Station
  t11  SORT_JS: both tables init at column 2
  t12  every data-sort on the value cells survives (sortable columns intact)

Run:  python3 test-f46.py [engine-path]
"""
import importlib.util
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timezone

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
spec = importlib.util.spec_from_file_location("mn", ENGINE)
mn = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mn)
NOW = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
mn.names = {}                          # name map global normally loaded in main()

# t1: version bump rides with the feature. Pinned as "minor >= 46", not "== 1.46.x":
# an exact pin here would make every later feature break this unrelated suite (F47
# checks the actual policy — minor == newest documented F-number — in test-f47.py).
check("t1 semver, minor at least 46", re.fullmatch(r"1\.\d+\.\d+", mn.MESHBOX_VERSION)
      and int(mn.MESHBOX_VERSION.split(".")[1]) >= 46, mn.MESHBOX_VERSION)

# t2: nodes-ever state gains snr_db — created, then overwritten by the newer sighting
td = tempfile.mkdtemp(prefix="f46-")
mn.NODES_EVER_FILE = os.path.join(td, "nodes-ever.json")
st = mn.update_nodes_ever([("AABB0011", 0, 16)], NOW)          # +4.00
check("t2a snr_db on create", st["AABB0011"]["snr_db"] == 4.0, st["AABB0011"])
st = mn.update_nodes_ever([("AABB0011", 0, -100)], NOW)        # -25.00, newer
check("t2b snr_db overwritten", st["AABB0011"]["snr_db"] == -25.0
      and st["AABB0011"]["best_db"] == 4.0, st["AABB0011"])
st = mn.update_nodes_ever([("AABB0011", 600, 99)], NOW)        # older row, +24.75
check("t2c older row never regresses snr_db", st["AABB0011"]["snr_db"] == -25.0,
      st["AABB0011"])

# t3: meshcom side same behaviour (state file relocated into the tmp dir)
mn.MESHCOM_EVER_FILE = os.path.join(td, "meshcom-ever.json")
mc = mn.update_meshcom_ever([{"call": "TEST-1", "age_s": 3600, "snr_db": 3.5,
                              "gw": "N"}], NOW)                # event at 11:00
check("t3a meshcom snr_db on create", mc["TEST-1"]["snr_db"] == 3.5, mc["TEST-1"])
newer = [{"call": "TEST-1", "age_s": 0, "snr_db": -2.0, "gw": "Y"}]     # 2nd hearing
mc = mn.update_meshcom_ever(newer, NOW)
check("t3b meshcom snr_db overwritten", mc["TEST-1"]["snr_db"] == -2.0
      and mc["TEST-1"]["best_db"] == 3.5 and mc["TEST-1"]["gw"] == "Y", mc["TEST-1"])
again = [{"call": "TEST-1", "age_s": 0, "snr_db": -2.0, "gw": "N"}]     # same event re-served
mc = mn.update_meshcom_ever(again, NOW)
check("t3c same event re-served keeps snr_db", mc["TEST-1"]["snr_db"] == -2.0
      and mc["TEST-1"]["sightings"] == 2, mc["TEST-1"])
older = [{"call": "TEST-1", "age_s": 7200, "snr_db": 9.9, "gw": "N"}]   # event 2 h old
mc = mn.update_meshcom_ever(older, NOW)
check("t3d older event never regresses snr_db", mc["TEST-1"]["snr_db"] == -2.0,
      mc["TEST-1"])

# t4..t7: merged table rendering
STATE = {
    "AABB0011": {"first": "x", "last": "2026-12-06 12:00:00 UTC", "sightings": 9,
                 "best_db": 4.0, "worst_db": -25.0, "snr_db": -25.0},   # history row
}
table = mn.build_merged_table([("AABB0011", 0, 16)], dict(STATE, CCDD0022={
    "first": "x", "last": "2026-12-05 12:00:00 UTC", "sightings": 3,
    "best_db": 2.0, "worst_db": -9.0, "snr_db": 2.0}), NOW)
check("t4 headers", ">SNR<" in table and ">Last SNR (dB)<" in table
      and table.find(">SNR<") < table.find(">Last SNR (dB)<")
      and ">SNR (dB)<" not in table, table[:400])
live = table[table.find("AABB0011"):][:420]
check("t5 live row full colour, two cells",
      '<td class="snr" style="color:#7f7">' in live
      and '<td class="num" style="color:#7f7" title="heard this run" '
          'data-sort="4.00">+4.00</td>' in live, live)
hist = table[table.find("CCDD0022"):][:420]
check("t6 history row dim + ISO title",
      'style="color:#5b8b5b"' in hist
      and 'title="2026-12-05 12:00:00 UTC" data-sort="2.00">+2.00' in hist, hist)
old = mn.build_merged_table([], {"OLD00001": {"first": "x", "last": "2026-12-05 12:00:00 UTC",
                                              "sightings": 1, "best_db": 1.0,
                                              "worst_db": 1.0}}, NOW)
check("t7 pre-F46 entry: empty bar + '-'",
      '<td class="snr"></td>' in old and '<td class="num">-</td>' in old,
      old[old.find("OLD00001"):][:380])

# t8: meshcom live wins, fallback dim
mstate = {"TEST-1": {"first": "x", "last": "2026-12-06 11:00:00 UTC", "sightings": 2,
                     "best_db": 3.5, "worst_db": -2.0, "snr_db": -2.0, "gw": "Y"}}
m_live = mn.build_meshcom_table(mstate, {"TEST-1": 3.5}, NOW)
m_stale = mn.build_meshcom_table(mstate, {}, NOW)
check("t8a meshcom live", 'title="heard this run" data-sort="3.50">+3.50' in m_live,
      m_live[m_live.find("TEST-1"):][:400])
check("t8b meshcom fallback dim snr_db",
      'style="color:#5b8b5b" title="2026-12-06 11:00:00 UTC" data-sort="-2.00">-2.00'
      in m_stale, m_stale[m_stale.find("TEST-1"):][:400])

# t9: shared colgroup in both builders, identical widths
widths = re.findall(r'width:\d+%', mn.COLGROUP_HTML)
check("t9 colgroup shared", len(widths) == 8 and mn.COLGROUP_HTML in table
      and mn.COLGROUP_HTML in m_live and sum(int(w[6:-1]) for w in widths) == 100,
      widths)

# t10: meshcom rows gained the empty Node cell -> 8 cells per row
row = re.search(r'<tr data-order="0">.*?</tr>', m_live, re.S).group(0)
check("t10 meshcom 8 cells, empty Node", row.count("<td") == 8
      and re.search(r'</td><td></td>', row) is not None, row)

# t11: JS init columns after the layout change
check("t11 SORT_JS init", "tbl-nodes' && ths.length > 2) ? 2" in mn.SORT_JS
      and "tbl-meshcom' && ths.length > 2) ? 2 : 0" in mn.SORT_JS)

# t12: sortable data-sort survives on value cells (bar cells intentionally don't)
check("t12 data-sort count", table.count('data-sort="4.00"') >= 1
      and '<td class="snr" style="color:#7f7" data-sort' not in table)

print(f"\nOK test-f46: {len(PASS)} checks")
