#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""F43 regression suite — one table design: every kv table is left-aligned.

User spec 2026-12-05: Operating system, Package source, Reboot policy and Boot
guard tables were compact islands centered on the page while every sortable
table spans full width from the left margin. The `table.kv` rule now matches
the page (width:100%, margin flush left); the header facts table follows the
same rule — one design for every table.

  t1  CSS: table.kv is width:100% and margin:0 0 14px — no centering left
  t2  Operating system and Package source render as kv tables
  t3  Reboot policy and Boot guard render as kv tables (live boot_guard state)
  t4  the header facts table (tbl-head) is a kv table too — same rule, no
      exception carved back out
  t5  numeric cells (td.num) keep right alignment — unification is about the
      table box, not about turning numbers into text walls

Run:  python3 test-f43.py [engine-path]
"""
import importlib.util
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
        if os.path.isfile(os.path.join(os.path.dirname(HERE), "tests", name)):
            return os.path.join(os.path.dirname(HERE), "tests", name)
    raise SystemExit(f"{name} not found next to this suite")


ENGINE = sys.argv[1] if len(sys.argv) > 1 else _find("mesh-neighbors.py")
spec = importlib.util.spec_from_file_location("mn", ENGINE)
mn = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mn)

td = tempfile.mkdtemp(prefix="f43-")
NOW = datetime(2026, 12, 6, 4, 0, tzinfo=timezone.utc)


def page_path():
    return os.path.join(td, "page.html")


def page_with(**kw):
    path = page_path()
    old = mn.HTML_OUT
    mn.HTML_OUT = path
    try:
        mn.write_html(rows=[], now_utc=NOW, nodes_ever={}, **kw)
        return open(path, encoding="utf-8").read()
    finally:
        mn.HTML_OUT = old


# live boot_guard state on temp files (same pattern as test-f39's guard helper)
def files(boot_id, uptime_s):
    bid = os.path.join(td, f"boot-id-{boot_id}")
    with open(bid, "w") as f:
        f.write(boot_id)
    up = os.path.join(td, f"uptime-{boot_id}")
    with open(up, "w") as f:
        f.write(f"{uptime_s}.0 0.0\n")
    return bid, up


hist = os.path.join(td, "hist.json")
lock = os.path.join(td, "lock.json")
bid, up = files("boot-A", 600)
boot_st = mn.boot_guard(NOW, cfg=mn.BOOT_GUARD, history_path=hist, rescue_path=lock,
                        boot_id_file=bid, uptime_file=up,
                        stat_file=os.path.join(td, "no-stat"))

FACTS = {"os_pretty": "Debian GNU/Linux 13 (trixie)", "kernel": "6.18.60+rpt-rpi-v8",
         "arch": "aarch64", "model": "Raspberry Pi 3 Model B Plus Rev 1.3",
         "mem_memtotal_kb": 926_720, "mem_memavailable_kb": 548_864,
         "load": ("0.30", "0.19", "0.12"), "system_state": "running",
         "failed_units": 0}
CNT = {"count": 0, "counted_utc": "2026-12-06 03:50 UTC",
       "counted_epoch": int(NOW.timestamp()) - 600}
APT_ST = {"reachable": True, "host": "198.51.100.30", "port": 3142,
          "selected": "198.51.100.30:3142",
          "selected_epoch": int(NOW.timestamp()) - 7200, "index_date": "20261205"}

page = page_with(os_facts=FACTS, apt_cnt=CNT, apt_st=APT_ST, nets=[],
                 boot_st=boot_st, storages=[])

# ------------------------------------------------------------------------ t1
css = re.search(r"<style>(.*?)</style>", page, re.S)
check("t1 kv rule is full width and flush left",
      css is not None
      and re.search(r"table\.kv \{\s*width:100%; margin:0 0 14px;", css.group(1)),
      css.group(0)[:300] if css else "no <style>")
check("t1 no centering margin survives anywhere in the kv rule",
      "margin:0 auto" not in re.search(r"table\.kv \{[^}]*\}", css.group(1)).group(0),
      re.search(r"table\.kv \{[^}]*\}", css.group(1)).group(0))

# ----------------------------------------------------------------------- t2
i_os = page.find("<h3>Operating system</h3>")
i_ps = page.find("<h3>Package source</h3>")
check("t2 Operating system and Package source are kv tables",
      0 <= i_os and 'class="kv"' in page[i_os:page.find("</table>", i_os)]
      and 0 <= i_ps and 'class="kv"' in page[i_ps:page.find("</table>", i_ps)],
      str((i_os, i_ps)))

# ----------------------------------------------------------------------- t3
i_rp = page.find("<h3>Reboot policy</h3>")
i_bg = page.find("<h3>Boot guard</h3>")
check("t3 Reboot policy and Boot guard carry kv tables (kv or sortable kv)",
      0 <= i_rp and re.search(r'class="(sortable )?kv"', page[i_rp:i_bg]) is not None
      and 0 <= i_bg and re.search(r'class="(sortable )?kv"',
                                  page[i_bg:page.find("<h3>", i_bg + 5)]) is not None,
      str((i_rp, i_bg)))

# ------------------------------------------------------------------------ t4
check("t4 the header facts table follows the same kv rule (no exception)",
      'class="kv" id="tbl-head"' in page
      and not re.search(r"#tbl-head \{[^}]*margin:0 auto", css.group(1)), "")

# ------------------------------------------------------------------------ t5
check("t5 kv numeric cells stay right-aligned (td.num rule untouched)",
      re.search(r"table\.kv td\.num \{\s*text-align:right;", css.group(1)) is not None
      and "td.num" in css.group(1), "")

print(f"\nF43 suite: {len(PASS)} checks passed")
