#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""F38 regression suite — header facts block + "Next reboot ..." line.

The page used to answer "when did this box boot?" but never "when will it
reboot?". On 2026-12-02 that gap cost time: while the box rebooted every minute
nothing on the page said whether the policy was armed, blocked or idle. F38
groups the header into one facts table (MeshCore / MeshCom / Started / Updated /
Next reboot, same look as the sections below) and puts the answer in the same
format as the Started line: "2026-12-06 03:15 UTC (in 3 d 5 h)" or "not planned".

  t1  next_reboot_at: quiet box -> "not planned (no kernel pending)"
  t2  next_reboot_at: disabled policy -> "not planned (policy off)"
  t3  next_reboot_at: last reboot still in the keep window -> named in the label
  t4  pending + window open + green gates -> epoch = now, window named
  t5  pending + window open + blockers -> no epoch, "held: <first blockers>"
  t6  pending outside the window -> epoch = next window start, minute format
  t7  budget blocks the next window -> that window is skipped, named in label
  t8  reboot_no_effect -> "needs a human", no epoch
  t9  dry-run is visible in the label, an in-window dry-run too
  t10 ISO strings match the Started format the page already uses
  t11 render_reboot_span: countdown span only with an epoch, colour per state
  t12 labels are escaped - a blocker can never inject markup
  t13 no label ever contains a shutdown word (the "never a shutdown" rule, on the
      page too)
  t14 write_html: Next reboot row + meta tag when scheduled
  t15 write_html: no meta tag, no countdown span when nothing is planned
  t16 policy block renders as a table; the boots table is sortable and red on
      an unexpected boot
  t17 ticker JS drives nextrb-in from meta[next-reboot]; node --check passes

Run:  python3 test-f38.py [engine-path]
Defaults resolve for both the repo root and the flat staging layout.

Host-independent on purpose (F36 lesson): no systemctl, no reboot, no real
state files - the states are handed in as plain dicts.
"""
import importlib.util
import json
import os
import re
import shutil
import subprocess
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


def load_engine(path, alias="mn"):
    spec = importlib.util.spec_from_file_location(alias, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mn = load_engine(ENGINE)

td = tempfile.mkdtemp(prefix="f38-")

SUN = datetime(2026, 12, 6, 3, 20, tzinfo=timezone.utc)      # inside Sun 03:15 +90 min
WED = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)      # far outside the window
OLD_K, NEW_K = "6.18.50+rpt-rpi-v8", "6.18.60+rpt-rpi-v8"

CFG = dict(mn.REBOOT_DEFAULTS)
CFG.update({"enable": True, "dry_run": False, "window_dow": 6, "window_hm": (3, 15),
            "window_tolerance_min": 90, "max_per_week": 1, "min_interval_h": 20,
            "mark_keep_min": 1440, "reserved_v4": "198.51.100.20"})

QUIET = {"window": "Sun 03:15 UTC", "pending_kernel": None, "blockers": [],
         "running_kernel": OLD_K, "installed_kernel": OLD_K, "reboots": []}
PENDING = dict(QUIET, pending_kernel=NEW_K, reboots=[], window_open=True,
               pending_since="2026-12-06 03:20:00 UTC",
               pending_since_epoch=int(SUN.timestamp()))


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


# ------------------------------------------------- t1 quiet box, nothing planned
n1 = mn.next_reboot_at(QUIET, SUN, CFG)
check("t1 a quiet box says not planned, with no epoch to count down to",
      n1["state"] == "none" and n1["epoch"] is None and n1["iso"] is None
      and n1["label"] == "not planned (no kernel pending)", json.dumps(n1))

# ------------------------------------------------------------ t2 policy switched off
n2 = mn.next_reboot_at(PENDING, SUN, dict(CFG, enable=False))
check("t2 a disabled policy never promises a reboot - even with a pending kernel",
      n2["state"] == "off" and n2["epoch"] is None
      and n2["label"] == "not planned (policy off)", json.dumps(n2))
n2b = mn.next_reboot_at(None, SUN, dict(CFG, enable=True))
check("t2 no state file at all reads as off, not as an error",
      n2b["state"] == "off" and n2b["epoch"] is None, json.dumps(n2b))

# ----------------------------------------------------- t3 last reboot still recent
recent = dict(QUIET, reboots=[{"at_epoch": int((SUN - timedelta(hours=3, minutes=21)
                                               ).timestamp()), "kind": "policy",
                               "reason": "pending kernel", "observed": True}])
n3 = mn.next_reboot_at(recent, SUN, CFG)
check("t3 a reboot inside the keep window is named in the same words as the tag",
      n3["state"] == "none" and n3["epoch"] is None
      and n3["label"] == "not planned (last reboot 3 h 21 m ago)", json.dumps(n3))

# ------------------------------------------ t4 pending, window open, gates green
n4 = mn.next_reboot_at(PENDING, SUN, CFG)
check("t4 inside the window with green gates the epoch is now",
      n4["state"] == "soon" and n4["epoch"] == int(SUN.timestamp()), json.dumps(n4))
check("t4 the label names the window, so the date is not a mystery",
      n4["label"] == "2026-12-06 03:20:00 UTC — in the window Sun 03:15 UTC",
      n4["label"])

# ------------------------------------------- t5 pending but blocked by the gates
BLOCKED = dict(PENDING, blockers=["U_Bat 3712 mV < 3800 mV", "net-heal episode running (4 min)"])
n5 = mn.next_reboot_at(BLOCKED, SUN, CFG)
check("t5 a blocked reboot is a hold, never a countdown",
      n5["state"] == "hold" and n5["epoch"] is None, json.dumps(n5))
check("t5 the hold names the blockers that are in the way",
      n5["label"].startswith("held: U_Bat 3712 mV < 3800 mV; net-heal episode running")
      and "2026-12-06" not in n5["label"], n5["label"])

# ------------------------------------------------- t6 pending outside the window
n6 = mn.next_reboot_at(dict(QUIET, pending_kernel=NEW_K, window_open=False), WED, CFG)
want = mn.next_window_start(WED, CFG)
check("t6 outside the window the answer is the next window start",
      n6["state"] == "planned" and n6["epoch"] == int(want.replace(second=0,
                                                                   microsecond=0)
                                                      .timestamp()), json.dumps(n6))
check("t6 an unscheduled minute has no fake seconds - a window is a slot",
      n6["iso"] == "2026-12-13 03:15 UTC" and n6["label"] == "2026-12-13 03:15 UTC",
      json.dumps(n6))

# -------------------------------------------------- t7 budget skips a whole window
USED = dict(QUIET, pending_kernel=NEW_K, window_open=False, reboots=[
    {"at_epoch": int((SUN + timedelta(minutes=5)).timestamp()), "kind": "policy",
     "reason": "pending kernel", "observed": True}])
n7 = mn.next_reboot_at(USED, WED, CFG)
check("t7 a used-up budget is said out loud, with the real first open window",
      n7["state"] == "hold" and n7["epoch"] is None
      and "1/1 reboots in the last 7 d" in n7["label"]
      and "first open window 2026-12-20 03:15:00 UTC" in n7["label"], n7["label"])

# ------------------------------------------------------------- t8 needs a human
DEAD = dict(PENDING, reboot_no_effect=NEW_K)
n8 = mn.next_reboot_at(DEAD, SUN, CFG)
check("t8 a reboot that changed nothing stops asking for another",
      n8["state"] == "stop" and n8["epoch"] is None
      and n8["label"] == "needs a human (a reboot for this kernel changed nothing)",
      json.dumps(n8))

# ------------------------------------------------------------------ t9 dry-run
n9 = mn.next_reboot_at(PENDING, SUN, dict(CFG, dry_run=True))
check("t9 an in-window dry-run says so",
      n9["state"] == "soon" and n9["label"].endswith("(dry-run)"), n9["label"])
n9b = mn.next_reboot_at(dict(QUIET, pending_kernel=NEW_K, window_open=False), WED,
                        dict(CFG, dry_run=True))
check("t9 a planned dry-run is visible too - the page must not imply it is armed",
      n9b["label"] == "2026-12-13 03:15 UTC (dry-run)", n9b["label"])

# --------------------------------------------------------- t10 the date format
ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}(:\d{2})? UTC$")
check("t10 every ISO the header prints is in the Started-line format",
      all(ISO_RE.match(x["iso"]) for x in (n4, n6, n7, n9b) if x["iso"]),
      str([x["iso"] for x in (n4, n6, n7, n9b)]))

# -------------------------------------------------------------- t11 span colours
s11 = mn.render_reboot_span(n6)
check("t11 a scheduled reboot gets the countdown span the JS fills",
      '<span id="nextrb-in">' in s11 and "rb-planned" in s11, s11)
check("t11 an unplanned reboot has no span to count down",
      'id="nextrb-in"' not in mn.render_reboot_span(n1)
      and "rb-none" in mn.render_reboot_span(n1))
check("t11 the stop state is rendered to stand out",
      "rb-stop" in mn.render_reboot_span(n8) and "rb-hold" in mn.render_reboot_span(n5))

# ------------------------------------------------------------- t12 escaping
XSS = dict(PENDING, blockers=['<img src=x onerror="alert(1)">'])
s12 = mn.render_reboot_span(mn.next_reboot_at(XSS, SUN, CFG))
check("t12 a blocker string can never inject markup into the header",
      "<img" not in s12 and "&lt;img" in s12, s12)

# ------------------------------------------------- t13 the never-shutdown rule here
check("t13 no next-reboot label contains a shutdown word",
      not any(word in (x["label"] or "").lower()
              for x in (n1, n2, n3, n4, n5, n6, n7, n8, n9, n9b)
              for word in mn.REBOOT_FORBIDDEN_CMDS),
      str([x["label"] for x in (n1, n2, n3, n4, n5, n6, n7, n8, n9, n9b)]))

# ------------------------------------------------------------------ t14 the page
ROWS = [("AABB0011", 20, -160)]
BOOTED = {"at_epoch": int((SUN - timedelta(minutes=4)).timestamp()), "kind": "unexpected",
          "reason": "power cycle during relocation", "observed": True,
          "boot_started": "2026-12-06 03:16:02 UTC"}
OLDER = {"at_epoch": int((SUN - timedelta(minutes=17)).timestamp()), "kind": "policy",
         "reason": "pending kernel " + NEW_K, "observed": True, "rc": 0,
         "boot_started": "2026-12-06 03:03:11 UTC"}


def render(out, **kw):
    old_out = mn.HTML_OUT
    mn.HTML_OUT = out
    try:
        mn.write_html(rows=ROWS, now_utc=SUN, nodes_ever={}, **kw)
        with open(out, encoding="utf-8") as f:
            return f.read()
    finally:
        mn.HTML_OUT = old_out


page = render(os.path.join(td, "planned.html"),
              reboot_st=dict(PENDING, reboots=[OLDER, BOOTED]))
check("t14 the header asks the new question and answers it with a countdown",
      '<tr><th>Next reboot</th>' in page and '<span id="nextrb-in">' in page
      and '<meta name="next-reboot"' in page, page[page.find("<body>"):][:520])
check("t14 the meta tag carries the scheduled instant as an aware ISO timestamp",
      re.search(r'<meta name="next-reboot" content="2026-12-06T03:20:00\+00:00">', page),
      page[page.find("<meta name=\"started\""):][:200])
check("t14 Started/Updated/Next reboot are three rows of one table",
      page.count('<table class="kv" id="tbl-head">') == 1
      and page.find("<tr><th>Started</th>") < page.find("<tr><th>Updated</th>")
      < page.find("<tr><th>Next reboot</th>"), page[page.find("<body>"):][:420])

plain = render(os.path.join(td, "quiet.html"), reboot_st=QUIET)
check("t15 nothing planned -> no meta tag, no countdown, but the row still answers",
      '<meta name="next-reboot"' not in plain and 'id="nextrb-in"' not in plain
      and "not planned (no kernel pending)" in plain)
check("t15 a box without a state file still shows the row (policy off)",
      "not planned (policy off)" in render(os.path.join(td, "off.html")))

# ------------------------------------------------- t16 policy block as a table
check("t16 the policy block is a facts table, not a bullet list",
      '<tr><th>Policy</th>' in page and '<tr><th>Next reboot</th>' in page
      and '<tr><th>Reserved address</th>' in page
      and page.count("<tr><th>") > 4, page[page.find("<h3>Reboot policy</h3>"):][:700])
check("t16 the boots this engine saw are a sortable table with both clocks",
      'id="tbl-boots"' in page and page.count('data-sort="') > 4
      and "(4 m 00 s ago)" in page and "2026-12-06 03:16:02 UTC" in page,
      page[page.find("tbl-boots"):][:400])
check("t16 an unexpected boot is still the red thing on the page",
      'style="color:#c33">unexpected' in page, page[page.find("tbl-boots"):][:400])
check("t16 the newest boot is listed first (the storm reads top-down)",
      re.search(r'<tbody><tr><td data-sort="' + str(BOOTED["at_epoch"]) + '">', page)
      and page.find('data-sort="' + str(BOOTED["at_epoch"]) + '"')
      < page.find('data-sort="' + str(OLDER["at_epoch"]) + '"'),
      page[page.find("tbl-boots"):][:300])
check("t16 a failed reboot command keeps its rc in the table",
      "rc=0" in page, page[page.find("tbl-boots"):][:600])

# ------------------------------------------------------ t17 the ticker drives it
m = re.search(r"<script>\s*\(function \(\) \{\s*var t0 =.*?</script>", page, re.S)
check("t17 the ticker IIFE can be extracted from the full page", m is not None)
js = m.group(0)
check("t17 the ticker reads meta[next-reboot] and fills nextrb-in",
      "meta[name=next-reboot]" in js and "nextrb-in" in js, js[-700:])
if shutil.which("node"):
    jsf = os.path.join(td, "ticker.js")
    with open(jsf, "w", encoding="utf-8") as f:
        f.write(js.replace("</script>", "").replace("<script>", ""))
    rc = subprocess.run(["node", "--check", jsf], capture_output=True, text=True)
    check("t17 node --check accepts the extended ticker script", rc.returncode == 0,
          (rc.stderr or rc.stdout)[:400])
else:
    print("SKIP t17 node --check (node not installed)")

print(f"\nF38: {len(PASS)} checks passed")
shutil.rmtree(td, ignore_errors=True)
