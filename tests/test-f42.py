#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""F42 regression suite — Operating system section + package-source block moved up.

User spec 2026-12-05: OS facts (distro, kernel, hardware, memory, load, systemd
health, open updates, last dpkg action) before "Network interfaces"; the F41
Package source block joins it directly below (one question chain), and the
"next apt contact" question is answered with the STATIC maintenance-window
slot (F41 decided: manual, never a timer) instead of an invented schedule.

  t1   page order: Operating system < Package source < Network interfaces
  t2   None switch: os_facts=None hides the section; {} renders the hint
  t3   rows: distro, kernel+arch, hardware, memory, load; missing keys drop rows
  t4   dpkg.log tail: last 'status installed' wins, junk ignored, no file -> None
  t5   dpkg row rendering: stamp — package version
  t6   upgradable count parses both apt-list spellings, ignores hints
  t7   TTL cache: fresh count -> no runner call; expired -> recount + rewrite
  t8   failing apt list keeps the old count; older than 2 TTLs shouts
  t9   no count at all -> "unknown (apt list failed)" in red
  t10  zero count renders "none"
  t11  services row: failed units / degraded shout, clean state does not
  t12  window row in Package source: open now (inside) vs next slot + countdown
  t13   constants: TTL 30 min, state file in STATE_DIR
  t14  the OS reads are local only — no network call in any new function

Run:  python3 test-f42.py [engine-path]
"""
import importlib.util
import inspect
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timedelta, timezone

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

td = tempfile.mkdtemp(prefix="f42-")
# 2026-12-06 is the Sunday of the example reboot window (Sun 03:15 UTC default).
NOW = datetime(2026, 12, 6, 4, 0, tzinfo=timezone.utc)

FACTS = {
    "os_pretty": "Debian GNU/Linux 12 (bookworm)",
    "kernel": "6.12.10+rpt-rpi-v8", "arch": "aarch64",
    "model": "Raspberry Pi 4 Model B Rev 1.4",
    "mem_memtotal_kb": 4 * 1024 * 1024, "mem_memavailable_kb": 3 * 1024 * 1024,
    "load": ("0.12", "0.08", "0.03"),
    "system_state": "running", "failed_units": 0,
    "dpkg_last": ("2026-12-05 14:31:02", "linux-image-rpi-v8", "1:6.12.10-1"),
}
CNT = {"count": 7, "counted_utc": "2026-12-06 03:40 UTC",
       "counted_epoch": int((NOW - timedelta(minutes=20)).timestamp())}
APT_ST = {"reachable": True, "host": "198.51.100.30", "port": 3142,
          "selected": "198.51.100.30:3142",
          "selected_epoch": int((NOW - timedelta(hours=2)).timestamp()),
          "index_date": "20261130"}

# ----------------------------------------------------------------------- t1/t2
_page_no = [0]


def page_with(**kw):
    _page_no[0] += 1
    path = os.path.join(td, f"page-{_page_no[0]}.html")
    old = mn.HTML_OUT
    mn.HTML_OUT = path
    try:
        mn.write_html(rows=[], now_utc=NOW, nodes_ever={}, **kw)
        return open(path, encoding="utf-8").read()
    finally:
        mn.HTML_OUT = old


page = page_with(os_facts=FACTS, apt_cnt=CNT, apt_st=APT_ST, nets=[])
i_os = page.find("<h3>Operating system</h3>")
i_apt = page.find("<h3>Package source</h3>")
i_net = page.find("<h3>Network interfaces</h3>")
i_net = i_net if i_net >= 0 else page.find("<h3>Network interfaces</h3>")
check("t1 page: OS < Package source < Network interfaces (both section marks found)",
      0 <= i_os < i_apt < i_net, str((i_os, i_apt, i_net)))
check("t2 None switch: os_facts=None removes the section entirely",
      "<h3>Operating system</h3>" not in page_with(os_facts=None, apt_st=APT_ST,
                                                   nets=[]), "")
p_empty = page_with(os_facts={}, apt_st=None)
check("t2 empty facts dict still renders the hint (no silent hole)",
      "<h3>Operating system</h3>" in p_empty and "no OS facts readable" in p_empty,
      p_empty[p_empty.find("Operating system"):][:160])

# ------------------------------------------------------------------------ t3
html_full = mn.render_os_html(FACTS, CNT, APT_ST, NOW)
check("t3 distro, kernel+arch, hardware, memory and load rows all render",
      "Debian GNU/Linux 12 (bookworm)" in html_full
      and "6.12.10+rpt-rpi-v8 (aarch64)" in html_full
      and "Raspberry Pi 4 Model B Rev 1.4" in html_full
      and "3.0 GiB available of 4.0 GiB" in html_full
      and "0.12 / 0.08 / 0.03" in html_full, html_full[:300])
html_min = mn.render_os_html({"kernel": "6.1.0", "os_pretty": "D"}, None, None, NOW)
check("t3 missing keys drop their rows (no Hardware/Memory/Services/Last rows)",
      "<th>Hardware</th>" not in html_min and "<th>Memory</th>" not in html_min
      and "<th>Services</th>" not in html_min
      and "<th>Last package action</th>" not in html_min
      and "<th>Kernel</th>" in html_min, html_min[:400])

# ---------------------------------------------------------------------- t4/t5
lg = os.path.join(td, "dpkg.log")
with open(lg, "w", encoding="utf-8") as f:
    f.write("2026-12-01 10:00:00 upgrade pkg-a 1 2\n"
            "2026-12-01 10:00:01 status half-configured pkg-a 2\n"
            "junk line without format\n"
            "2026-12-03 08:00:00 status installed pkg-a 2\n"
            "2026-12-05 14:31:02 status installed pkg-b 3.1-2\n")
check("t4 dpkg tail: last 'status installed' wins, other lines ignored",
      mn.dpkg_last_action(lg) == ("2026-12-05 14:31:02", "pkg-b", "3.1-2"),
      str(mn.dpkg_last_action(lg)))
check("t4 missing log -> None (row simply absent)",
      mn.dpkg_last_action(os.path.join(td, "nope.log")) is None, "")
check("t5 dpkg row shows stamp — package version",
      "2026-12-05 14:31:02 &mdash; linux-image-rpi-v8 1:6.12.10-1" in html_full,
      html_full[-300:])

# ------------------------------------------------------------------------ t6


def fake_runner(lines, rc=0):
    def run(argv, **kw):
        class R:
            stdout, returncode = lines, rc
        return R()
    return run


out6 = ("Listing...\n"
        "curl/7.88.1-1+deb12.7 amd64 [upgradable from: 7.88.1-1+deb12.6]\n"
        "openssl/3.0.15 amd64 [upgradable to: 3.0.16]\n"
        "N: There are other not-upgradable hints [in this output]\n")
p6 = os.path.join(td, "c6.json")
r6 = mn.apt_upgradable_state(NOW, path=p6, runner=fake_runner(out6))
check("t6 both upgradable spellings counted, hint lines not",
      r6["count"] == 2, str(r6))
r6b = mn.apt_upgradable_state(NOW, path=os.path.join(td, "c6b.json"),
                              runner=fake_runner("Listing...\n"))
check("t6 clean index counts zero", r6b["count"] == 0, str(r6b))

# ------------------------------------------------------------------------ t7
calls = []


def counting_runner(argv, **kw):
    calls.append(argv)
    class R:
        stdout, returncode = "x/1 amd64 [upgradable from: 0]\n", 0
    return R()


p7 = os.path.join(td, "c7.json")
mn.apt_upgradable_state(NOW, path=p7, ttl=1800, runner=counting_runner)
mn.apt_upgradable_state(NOW + timedelta(minutes=10), path=p7, ttl=1800,
                        runner=counting_runner)
check("t7 fresh cached count is reused without running apt again",
      len(calls) == 1, str(calls))
r7 = mn.apt_upgradable_state(NOW + timedelta(minutes=45), path=p7, ttl=1800,
                             runner=counting_runner)
check("t7 expired cache -> recount, new record written",
      len(calls) == 2 and r7["count"] == 1 and r7["counted_epoch"] > 0, str(r7))
disk = json.load(open(p7, encoding="utf-8"))
check("t7 record on disk round-trips (count + stamps)",
      disk["count"] == 1 and "counted_utc" in disk, str(disk))

# ------------------------------------------------------------------------ t8
r8 = mn.apt_upgradable_state(NOW + timedelta(minutes=90), path=p7, ttl=1800,
                             runner=fake_runner("", rc=100))
check("t8 failing apt list keeps the previous count (its age is shown anyway)",
      r8 is not None and r8["count"] == 1, str(r8))
html_stale = mn.render_os_html(FACTS, r8, APT_ST, NOW + timedelta(hours=4))
check("t8 a count older than two TTLs shouts",
      '<b style="color:#c33">1 package(s)' in html_stale, html_stale[-300:])

# ------------------------------------------------------------------------ t9
html_unk = mn.render_os_html(FACTS, None, APT_ST, NOW)
check("t9 no count at all -> unknown in red",
      '<b style="color:#c33">unknown (apt list failed)</b>' in html_unk,
      html_unk[-250:])

# ----------------------------------------------------------------------- t10
html_zero = mn.render_os_html(FACTS, {"count": 0, "counted_utc": "x",
                                      "counted_epoch": int(NOW.timestamp())},
                              None, NOW)
check("t10 zero pending renders 'none' without shouting",
      "<td>none" in html_zero and "#c33" not in html_zero.split("Open updates")[1],
      html_zero[-250:])

# ----------------------------------------------------------------------- t11
h_fail = mn.render_os_html(dict(FACTS, failed_units=2), None, None, NOW)
h_degr = mn.render_os_html(dict(FACTS, system_state="degraded", failed_units=0),
                           None, None, NOW)
check("t11 failed units shout", '<b style="color:#c33">running &middot; 2 failed'
      in h_fail, h_fail[-300:])
check("t11 degraded state shouts even with zero failed",
      '#c33' in h_degr.split("Services")[1], "")
check("t11 clean services row is quiet",
      "running &middot; 0 failed unit(s)" in html_full and "Services" and
      "#c33" not in html_full.split("<th>Services</th>")[1].split("</tr>")[0],
      html_full[-400:])

# ----------------------------------------------------------------------- t12
apt_html = mn.render_apt_source_html(APT_ST, NOW)
check("t12 package-source block carries the maintenance-window row",
      "<th>Maintenance window</th>" in apt_html, apt_html[:300])
check("t12 inside the window it says 'open now' (default slot Sun 03:15, NOW=04:00)",
      "open now" in apt_html and mn.window_label() in apt_html, apt_html[-400:])
win_out = mn.apt_window_tag(datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc))
check("t12 outside the window it names the next slot with a countdown",
      "next 2026-12-13 03:15 UTC" in win_out and "ahead)" in win_out, win_out)

# ----------------------------------------------------------------------- t13
check("t13 TTL constant is 30 min and the state file lives in STATE_DIR",
      mn.OS_APT_COUNT_TTL_S == 1800
      and mn.OS_STATE_FILE == os.path.join(mn.STATE_DIR, "os-facts.json"), "")

# ----------------------------------------------------------------------- t14
src = "".join(inspect.getsource(fn) for fn in
              (mn.load_os_facts, mn.apt_upgradable_state, mn.dpkg_last_action,
               mn.render_os_html, mn.apt_window_tag))
check("t14 new OS functions stay local: no socket/http/urllib/probe calls",
      not re.search(r"socket|urllib|http|requests|probe", src),
      re.findall(r".*(?:socket|urllib|http|requests|probe).*", src)[:2])

print(f"\nF42 suite: {len(PASS)} checks passed")
