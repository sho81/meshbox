#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""F39 regression suite — boot guard (boot history + rescue lock).

On 2026-12-02 the box was reset about thirteen times in thirteen minutes and
nothing in the software noticed: the engine logged one pass per boot, and with
F37 switched off a boot was not even classified. F39 keeps a boot history of the
box itself (written every pass, armed or not, fsynced before it can be lost) and
locks the box out of every automatic reboot while a boot storm is running. All
counting is done with /proc/uptime durations — this box has no RTC, so wall
clocks are wrong in exactly the situation the guard has to catch.

  t1  first pass records exactly one boot entry (no lifetime yet, no lock)
  t2  further passes in the same boot add nothing and fill the lifetime
  t3  an unmeasured previous boot is backfilled, a measured lifetime is kept;
      an unsynchronised clock is flagged
  t4  history stays capped at keep_boots
  t5  missing / damaged history file is survived
  t6  boot_storm(): the span comes from durations, unreadable durations count
      as a quick loss, and a normal pair of boots never trips it
  t7  the third short boot in the window writes rescue.lock
  t8  while the lock is in place the policy blocks and reboot_execute() refuses
      (-6) — the F37 gates being green does not help
  t9  manual out: an operator's `rm rescue.lock` holds - the same evidence does
      not re-lock, but the next short boot does
  t10 auto-clear after auto_clear_min without a further boot (relocation case)
  t11 the lock stands while the same short boots are still the newest evidence
  t12 next_reboot_at: rescue means needs-a-human, never a countdown
  t13 the ok-line tag shouts about the storm even with F37 off
  t14 the boot history table on the page, rescue block in red, works without
      any F37 state
  t15 box-config "boot_guard" overlay: thresholds, junk -> defaults, off
  t16 the history write is fsynced (file + directory), round-trip intact
  t17 the F36 ladder hands the rescue lock down to its fourth rung
  t18 boot-journal-snapshot.py: previous boot's journal on the stick, pruned,
      one boot-counter line per boot (a second medium, independent of the card)
  t19 the deploy artifacts carry the plan: journald 30 s sync + cap, stick
      mount data=ordered, snapshot unit ordered after stick and journald

Run:  python3 test-f39.py [engine-path]
Defaults resolve for both the repo root and the flat staging layout.

Host-independent on purpose: boot ids, uptime and both state files are all
pointed at a temp dir - no /proc, no root, no reboot.
"""
import glob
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

td = tempfile.mkdtemp(prefix="f39-")

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
CFG = dict(mn.BOOT_GUARD_DEFAULTS)          # 3 boots in 20 min, margin 60 s

_files = [0]


def files(boot_id="boot-A", uptime_s=600):
    """Fresh boot_id + /proc/uptime stand-ins per call."""
    _files[0] += 1
    n = _files[0]
    bid = os.path.join(td, f"boot_id-{n}")
    with open(bid, "w", encoding="ascii") as f:
        f.write(boot_id + "\n")
    up = os.path.join(td, f"uptime-{n}")
    with open(up, "w", encoding="ascii") as f:
        f.write(f"{uptime_s} {uptime_s}\n")
    return bid, up


def paths(tag):
    return (os.path.join(td, f"hist-{tag}.json"), os.path.join(td, f"lock-{tag}.json"))


def guard(boot_id="boot-A", uptime_s=600, tag=None, hist=None, lock=None, cfg=None,
          now=NOW):
    hist = hist or os.path.join(td, f"hist-{tag or 'x'}.json")
    lock = lock or os.path.join(td, f"lock-{tag or 'x'}.json")
    bid, up = files(boot_id, uptime_s)
    return mn.boot_guard(now, cfg=cfg or CFG, history_path=hist, rescue_path=lock,
                         boot_id_file=bid, uptime_file=up,
                         stat_file=os.path.join(td, "no-stat")), hist, lock


# --------------------------------------------------- t1 the very first boot seen
st1, hist1, lock1 = guard("boot-A", 30, tag="t1")
check("t1 one boot recorded, no lifetime yet, no lock",
      len(st1["boots"]) == 1 and st1["boots"][0]["boot_id"] == "boot-A"
      and st1["boots"][0]["lifetime_s"] is None and st1["rescue"] is None,
      json.dumps(st1["boots"]))
check("t1 the file on disk is what the state says",
      mn.load_boot_history(hist1)["boots"] == st1["boots"], hist1)

# -------------------------------------------------- t2 same boot, many minutes
st2, _, _ = guard("boot-A", 90, tag="t1", hist=hist1, lock=lock1)
st3, _, _ = guard("boot-A", 150, tag="t1", hist=hist1, lock=lock1)
check("t2 a pass inside the same boot adds no entry and refreshes no clock",
      len(st3["boots"]) == 1 and st3["boots"][0]["lifetime_s"] == 150,
      json.dumps(st3["boots"]))

# --------------------------------------------- t3 the next boot, plus a bad clock
st4, _, _ = guard("boot-B", 45, tag="t1", hist=hist1, lock=lock1)
check("t3 a measured lifetime beats the new boot's uptime (150 s stays 150 s)",
      len(st4["boots"]) == 2 and st4["boots"][0]["lifetime_s"] == 150
      and st4["boots"][1]["boot_id"] == "boot-B", json.dumps(st4["boots"]))
histU = os.path.join(td, "unmeasured.json")
mn.save_boot_history({"boots": [{"boot_id": "boot-U", "started_epoch": 1,
                                 "started": "?", "seen_epoch": 2,
                                 "lifetime_s": None}]}, histU)
stU2, _, _ = guard("boot-V", 45, tag="t1", hist=histU, lock=os.path.join(td, "unmeasured.lock"))
check("t3 an unmeasured boot is backfilled from the next boot's uptime",
      stU2["boots"][0]["lifetime_s"] == 45, json.dumps(stU2["boots"]))
st5, _, _ = guard("boot-C", 90000, tag="t1", hist=hist1, lock=lock1)
check("t3 an unsynchronised clock is flagged on the record (no RTC here)",
      st5["boots"][-1]["clock_slewed"] is True
      and not st5["boots"][-2]["clock_slewed"], json.dumps(st5["boots"]))

# ------------------------- t3b a measured lifetime is never replaced by the next boot
# The proof reboot on DK0MAV (2026-12-03) exposed this: a 22 h boot ended in a
# clean reboot, and the next pass overwrote its honest 79954 s with the fresh
# uptime of the new boot (49 s). Two healthy boots plus that phantom short boot
# read as a storm — the guard would have locked the box after one legitimate
# reboot. Backfilling is for unmeasured boots only.
histB, lockB = paths("t3b")
guard("boot-X", 80000, tag="t3b", hist=histB, lock=lockB)
guard("boot-X", 80050, tag="t3b", hist=histB, lock=lockB)   # honest per-minute reading
stB1, _, _ = guard("boot-Y", 49, tag="t3b", hist=histB, lock=lockB)
check("t3b the measured lifetime of a cleanly rebooted boot survives (no phantom short boot)",
      stB1["boots"][0]["lifetime_s"] == 80050, json.dumps(stB1["boots"]))
check("t3b no rescue lock from a single legitimate reboot",
      stB1["rescue"] is None and stB1["guard_tripped"] is False,
      json.dumps({k: stB1[k] for k in ("rescue", "guard_tripped", "storm_boots")}))
stB2, _, _ = guard("boot-Z", 55, tag="t3b", hist=histB, lock=lockB)
check("t3b only a never-measured boot is backfilled; the measured 80050 s stays untouched",
      [e["lifetime_s"] for e in stB2["boots"]] == [80050, 55, None],
      json.dumps(stB2["boots"]))

# ---------------------------------------------------------- t4 keep_boots cap
capped = dict(CFG, keep_boots=5)
hist4, lock4 = paths("t4")
for i in range(8):
    st6, hist4, lock4 = guard(f"boot-{i}", 3600 + i, tag="t4", hist=hist4, lock=lock4,
                              cfg=capped)
check("t4 the history stays capped and keeps the newest entries",
      len(st6["boots"]) == 5 and st6["boots"][-1]["boot_id"] == "boot-7"
      and [e["boot_id"] for e in st6["boots"]][0] == "boot-3",
      json.dumps([e["boot_id"] for e in st6["boots"]]))

# ------------------------------------------------------------- t5 broken input
hist5 = os.path.join(td, "broken.json")
with open(hist5, "w", encoding="ascii") as f:
    f.write('{"boots": [{"boot_id": "x"}, "junk", {')     # truncated by a power cut
st7, _, _ = guard("boot-D", 30, tag="t5", hist=hist5)
check("t5 a damaged history file costs the old entries, not the cron run",
      len(st7["boots"]) == 1 and st7["boots"][0]["boot_id"] == "boot-D",
      json.dumps(st7["boots"]))
check("t5 a missing file reads as empty",
      mn.load_boot_history(os.path.join(td, "nope.json"))["boots"] == [])

# ------------------------------------------------------------- t6 the arithmetic
short = [{"boot_id": "a", "started_epoch": 100, "lifetime_s": 45},
         {"boot_id": "b", "started_epoch": 150, "lifetime_s": 40},
         {"boot_id": "c", "started_epoch": 200, "lifetime_s": None}]
check("t6 three 45 s boots are a storm (span from durations, not from clocks)",
      mn.boot_storm(short, CFG) == (True, 3, 45 + 60 + 40 + 60), str(mn.boot_storm(short, CFG)))
long_ = [{"boot_id": "a", "started_epoch": 100, "lifetime_s": 45},
         {"boot_id": "b", "started_epoch": 150, "lifetime_s": 1200},
         {"boot_id": "c", "started_epoch": 1350, "lifetime_s": None}]
check("t6 one long-lived boot in the row breaks the storm (a planned reboot stays fine)",
      mn.boot_storm(long_, CFG)[0] is False, str(mn.boot_storm(long_, CFG)))
check("t6 two boots never trip - min_boots means what it says",
      mn.boot_storm(short[1:], CFG) == (False, 2, 40 + 60), str(mn.boot_storm(short[1:], CFG)))
unk = [{"boot_id": "a", "started_epoch": 1, "lifetime_s": None},
       {"boot_id": "b", "started_epoch": 2, "lifetime_s": None},
       {"boot_id": "c", "started_epoch": 3, "lifetime_s": None}]
check("t6 a boot killed mid pass counts as a quick loss, not as an unknown",
      mn.boot_storm(unk, CFG)[0] is True, str(mn.boot_storm(unk, CFG)))

# ------------------------------------------- t7 the third short boot locks the box
hist7, lock7 = paths("t7")
for bid, up in (("boot-1", 45), ("boot-2", 45)):
    st8, hist7, lock7 = guard(bid, up, tag="t7", hist=hist7, lock=lock7)
check("t7 two short boots are not yet a storm",
      st8["rescue"] is None and mn.load_rescue_lock(lock7) is None, json.dumps(st8["rescue"]))
st9, hist7, lock7 = guard("boot-3", 40, tag="t7", hist=hist7, lock=lock7)
check("t7 the third short boot writes the rescue lock with its evidence",
      st9["rescue"] is not None and st9["guard_tripped"] is True
      and st9["storm_boots"] == 3 and os.path.isfile(lock7), json.dumps(st9["rescue"]))

# ------------------------------------- t8 a locked box cannot reboot, gates or not
UPSG = {"stale_s": 5, "volts": {"U_Bat": 4191, "I_Rasp": 715}}
TEMPG = [{"source": "SoC", "c": 45.0}]
RCFG = dict(mn.REBOOT_DEFAULTS)
RCFG.update({"dry_run": False, "reserved_v4": "198.51.100.20"})
exec_path = os.path.join(td, "exec-state.json")
rc_locked = mn.reboot_execute("pending kernel 6.18.60", kind="policy", cfg=RCFG,
                              path=exec_path, marker_path=os.path.join(td, "marker.json"),
                              rescue=st9["rescue"])
class FakeCompleted:
    def __init__(self, returncode=0):
        self.returncode, self.stdout, self.stderr = returncode, "", ""


class FakeSubprocess:
    """Stands in for subprocess inside the engine module — t8 must never let a real
    `systemctl reboot` out (F37 lesson: that is the one call you cannot undo)."""

    SubprocessError = __import__("subprocess").SubprocessError

    def __init__(self):
        self.calls = []

    def run(self, argv, **kw):
        self.calls.append(list(argv))
        return FakeCompleted(0)


check("t8 reboot_execute refuses with the rescue lock in place (-6), marker stays unwritten",
      rc_locked == -6 and not os.path.exists(os.path.join(td, "marker.json"))
      and mn.load_reboot_state(exec_path) == {}, str(rc_locked))
_fake = FakeSubprocess()
_real_subprocess = mn.subprocess
mn.subprocess = _fake
try:
    rc_free = mn.reboot_execute("pending kernel 6.18.60", kind="policy", cfg=RCFG,
                                path=exec_path, marker_path=os.path.join(td, "marker.json"),
                                rescue=None)
finally:
    mn.subprocess = _real_subprocess
check("t8 the same call without the lock goes through (one sudo call, budget entry saved)",
      rc_free == 0 and len(_fake.calls) == 1 and _fake.calls[0][-1] == "reboot"
      and len(mn.load_reboot_state(exec_path).get("reboots") or []) == 1,
      f"rc={rc_free} calls={_fake.calls}")
check("t8 the policy-side blocker names the storm and the way out",
      any("boot storm detected" in b and "rescue.lock" in b
          for b in mn.boot_guard_blockers(st9["rescue"])),
      json.dumps(mn.boot_guard_blockers(st9["rescue"])))

# ------------------------------------------------ t9 / t11 getting out of rescue
st10, hist9, lock9 = guard("boot-3", 300, tag="t7", hist=hist7, lock=lock7)
check("t11 the lock stands while the same boots are still the newest evidence",
      st10["rescue"] is not None, json.dumps(st10["rescue"]))
os.remove(lock9)                       # the operator's way back out
st11, hist9, lock9 = guard("boot-3", 420, tag="t7", hist=hist9, lock=lock9)
check("t9 an operator deletes the lock file and the next pass stops shouting",
      st11["rescue"] is None and mn.load_rescue_lock(lock9) is None,
      json.dumps(st11["rescue"]))
st12, hist9, lock9 = guard("boot-4", 20, tag="t7", hist=hist9, lock=lock9)
check("t11 one clear is not a free pass: a new short boot in the row locks it again",
      st12["guard_tripped"] is True and st12["rescue"] is not None,
      json.dumps(st12["rescue"]))
hist10, lock10 = paths("t10")
calm = {"boots": [{"boot_id": "b1", "started_epoch": int((NOW - timedelta(minutes=180))
                                                          .timestamp()), "lifetime_s": 30},
                  {"boot_id": "b2", "started_epoch": int((NOW - timedelta(minutes=179))
                                                          .timestamp()), "lifetime_s": 30},
                  {"boot_id": "b3", "started_epoch": int((NOW - timedelta(minutes=178))
                                                          .timestamp()), "lifetime_s": None}]}
mn.save_boot_history(calm, hist10)
mn.save_rescue_lock({"at_epoch": int((NOW - timedelta(minutes=178)).timestamp()),
                     "boots": 3, "span_s": 120}, lock10)
st13, _, _ = guard("boot-steady", 7200, tag="t10", hist=hist10, lock=lock10,
                    cfg=dict(CFG, auto_clear_min=120))
check("t10 the lock clears itself after auto_clear_min without a new boot",
      st13["rescue"] is None and not os.path.exists(lock10)
      and len(st13["boots"]) == 4, json.dumps(st13["rescue"]))

# ------------------------------------------------- t12 the page must not promise
PEND = {"pending_kernel": "6.18.60+rpt-rpi-v8", "blockers": [], "window_open": True,
        "window": "Sun 03:15 UTC", "running_kernel": "6.18.50+rpt-rpi-v8"}
n12 = mn.next_reboot_at(PEND, NOW, RCFG, st9["rescue"])
check("t12 a locked box has no next reboot - not even a countdown",
      n12["state"] == "stop" and n12["epoch"] is None
      and n12["label"] == "needs a human (boot storm: rescue lock in place)",
      json.dumps(n12))
check("t12 the same state without the lock is planned again",
      mn.next_reboot_at(PEND, NOW, RCFG, None)["state"] in ("soon", "planned"))

# ------------------------------------------------------------------ t13 ok-line
check("t13 the ok-line shouts about a storm even when F37 has nothing to say",
      mn.reboot_tag(None, NOW, rescue=st9["rescue"]).startswith("reboot-policy RESCUE")
      and "boot storm" in mn.reboot_tag(None, NOW, rescue=st9["rescue"]),
      mn.reboot_tag(None, NOW, rescue=st9["rescue"]))
check("t13 no lock, no state -> still no tag at all",
      mn.reboot_tag(None, NOW, rescue=None) is None)

# -------------------------------------------------------------------- t14 page
ROWS = [("AABB0011", 20, -160)]
out14 = os.path.join(td, "storm.html")
old_out = mn.HTML_OUT
mn.HTML_OUT = out14
try:
    mn.write_html(rows=ROWS, now_utc=NOW, nodes_ever={}, reboot_st=None, boot_st=st9)
    page = open(out14, encoding="utf-8").read()
finally:
    mn.HTML_OUT = old_out
check("t14 the boot history table is on the page even with F37 off",
      'id="tbl-boot-history"' in page and "<h3>Boot guard</h3>" in page
      and page.count('data-sort="') >= 3, page[page.find("<h3>Boot guard</h3>"):][:400])
check("t14 rescue is said in red, with the file to delete",
      "RESCUE: boot storm" in page and lock7 in page
      and 'color:#c33' in page[page.find("<h3>Boot guard</h3>"):][:400],
      page[page.find("<h3>Boot guard</h3>"):][:300])
check("t14 the header answers needs-a-human while locked",
      "needs a human (boot storm: rescue lock in place)" in page,
      page[page.find("<tr><th>Next reboot</th>"):][:200])
check("t14 the policy block still shows the guard row without any F37 state",
      "Boot guard (F39)" in mn.render_reboot_html(None, NOW, boot_st=st9))
quiet_bs = dict(st9, rescue=None, guard_tripped=False)
page_q = os.path.join(td, "quiet-guard.html")
mn.HTML_OUT = page_q
try:
    mn.write_html(rows=ROWS, now_utc=NOW, nodes_ever={}, boot_st=quiet_bs)
    quiet_page = open(page_q, encoding="utf-8").read()
finally:
    mn.HTML_OUT = old_out
check("t14 guard armed but calm: the table renders and no RESCUE block shouts",
      'id="tbl-boot-history"' in quiet_page and "RESCUE" not in quiet_page
      and "boots within 20 min" in mn.render_reboot_html(None, NOW, boot_st=quiet_bs),
      quiet_page[quiet_page.find("<h3>Boot guard</h3>"):][:300])
check("t14 a lived boot shows its lifetime, the running one says so",
      "running" in mn.render_boot_guard_html(st9)
      and re.search(r"<td class=\"num\">(?:\d+ m )?\d+ s</td>",
                      mn.render_boot_guard_html(st9)),
      mn.render_boot_guard_html(st9)[:400])

# --------------------------------------------------------------- t15 config gate


def engine_with_cfg(cfg_block):
    d = os.path.join(td, "cfg-" + str(len(os.listdir(td))))
    os.makedirs(d, exist_ok=True)
    shutil.copy(ENGINE, os.path.join(d, "mesh-neighbors.py"))
    if cfg_block is not None:
        with open(os.path.join(d, "box-config.json"), "w", encoding="utf-8") as f:
            json.dump(cfg_block, f)
    return load_engine(os.path.join(d, "mesh-neighbors.py"),
                       alias="mn_ov" + str(abs(hash(str(cfg_block)))))


ov = engine_with_cfg({"boot_guard": {"min_boots": 5, "window_min": 45, "gap_margin_s": 90,
                                     "keep_boots": 100, "auto_clear_min": 0}})
check("t15 the boot_guard overlay applies every threshold",
      ov.BOOT_GUARD == {"enable": True, "min_boots": 5, "window_min": 45,
                        "gap_margin_s": 90, "keep_boots": 100, "auto_clear_min": 0},
      json.dumps(ov.BOOT_GUARD))
ov_bad = engine_with_cfg({"boot_guard": {"min_boots": 1, "window_min": 0,
                                         "gap_margin_s": "fast", "keep_boots": -3}})
check("t15 junk and too-small values fall back to the defaults",
      ov_bad.BOOT_GUARD["min_boots"] == mn.BOOT_GUARD_DEFAULTS["min_boots"]
      and ov_bad.BOOT_GUARD["window_min"] == mn.BOOT_GUARD_DEFAULTS["window_min"]
      and ov_bad.BOOT_GUARD["gap_margin_s"] == mn.BOOT_GUARD_DEFAULTS["gap_margin_s"]
      and ov_bad.BOOT_GUARD["keep_boots"] == mn.BOOT_GUARD_DEFAULTS["keep_boots"],
      json.dumps(ov_bad.BOOT_GUARD))
ov_off = engine_with_cfg({"boot_guard": {"enable": False}})
check("t15 the guard can be switched off (and then nothing is written)",
      ov_off.BOOT_GUARD["enable"] is False)
_bid_off, _up_off = files("boot-off", 60)
_h_off, _l_off = paths("t15off")
check("t15 switched off, boot_guard reads nothing and writes nothing",
      ov_off.boot_guard(NOW, history_path=_h_off, rescue_path=_l_off,
                        boot_id_file=_bid_off, uptime_file=_up_off,
                        stat_file=os.path.join(td, "no-stat")) is None
      and not os.path.exists(_h_off) and not os.path.exists(_l_off))
check("t15 no box-config at all keeps the DK0MAV defaults",
      mn.BOOT_GUARD == mn.BOOT_GUARD_DEFAULTS, json.dumps(mn.BOOT_GUARD))

# ------------------------------------------------------------- t16 durability
src = open(ENGINE, encoding="utf-8").read()
m_hist = re.search(r"def save_boot_history\(.*?\n(?=\ndef )", src, re.S)
check("t16 the history is written atomically and fsynced (file and directory)",
      m_hist is not None and "os.fsync" in m_hist.group(0)
      and "os.replace" in m_hist.group(0), (m_hist.group(0) if m_hist else "")[:300])
m_lock = re.search(r"def save_rescue_lock\(.*?\n(?=\ndef )", src, re.S)
check("t16 the rescue lock is fsynced too - it is the thing that must survive",
      m_lock is not None and "os.fsync" in m_lock.group(0))
rt = os.path.join(td, "roundtrip.json")
mn.save_boot_history({"boots": [{"boot_id": "z", "started_epoch": 5, "lifetime_s": 7}]}, rt)
check("t16 round-trip through the file keeps every field",
      mn.load_boot_history(rt)["boots"] == [{"boot_id": "z", "started_epoch": 5,
                                             "lifetime_s": 7}], open(rt).read()[:200])

# ------------------------------------------- t17 the F36 ladder honours the lock
nheal_cfg = dict(mn.NET_HEAL_DEFAULTS)
nheal_cfg.update({"iface": "wlan0", "after_min": 1, "cooldown_min": 1,
                  "max_attempts": 6, "keep_min": 60, "reboot_as_last_resort": True,
                  "max_reboots_per_episode": 1})
nets = {"ifaces": [{"iface": "wlan0", "state": "UP", "mac": "02:00:00:00:00:02",
                    "v4": [], "v6": [], "default": True}],
        "default": {"gateway": "198.51.100.1", "dev": "wlan0"}, "statics": []}
seen = []


class Rebooter:
    def __call__(self, reason, dry_run=None, kind="policy", rescue=None):
        seen.append({"reason": reason, "kind": kind, "rescue": rescue})
        return -6 if rescue else 0


nh_state = os.path.join(td, "net-heal.json")
for i in range(8):
    mn.net_self_heal(nets, NOW + timedelta(minutes=i), cfg=nheal_cfg,
                     runner=lambda argv: 0, rebooter=Rebooter(), path=nh_state,
                     rescue=st9["rescue"])
check("t17 the fourth ladder rung is handed the rescue lock and stays down",
      seen and all(c["rescue"] == st9["rescue"] for c in seen) and seen[0]["kind"] == "net-heal",
      json.dumps(seen[:2]))

# ------------------------------------------- t18 the stick side: snapshot + counter
snap_src = os.path.join(os.path.dirname(HERE), "boot-journal-snapshot.py")
if not os.path.isfile(snap_src):
    snap_src = os.path.join(HERE, "boot-journal-snapshot.py")
check("t18 the snapshot service ships next to the engine",
      os.path.isfile(snap_src))
rc_c = subprocess.run([sys.executable, "-m", "py_compile", snap_src],
                      capture_output=True, text=True)
check("t18 boot-journal-snapshot.py compiles", rc_c.returncode == 0,
      (rc_c.stderr or rc_c.stdout)[:300])

# fake journalctl: one json line naming the previous boot (a NEW id per probe,
# like the real thing after a reboot), then plain text lines
def fake_bid(n):
    return "%08d" % n + "cafe" + "0" * 40      # a boot id as journalctl prints it


BOOTID_FAKE = fake_bid(1)
fake_jc = os.path.join(td, "fake-journalctl")
jc_n = os.path.join(td, "jc-count")
with open(fake_jc, "w", encoding="utf-8") as f:
    f.write('#!/bin/sh\n'
            f'n=$(cat {jc_n} 2>/dev/null || echo 0); n=$((n+1)); echo $n > {jc_n}\n'
            'if [ "$2" = "-1" ] && [ "$3" = "--no-pager" ] && [ "$4" = "-o" ] '
            '&& [ "$5" = "json" ]; then\n'
            '  printf \'{"_BOOT_ID":"%08dcafe' + "0" * 40 + '"}\\n\' "$n"\n'
            'else\n'
            '  echo "2026-12-06T03:16:02+00:00 raspi-mesh kernel: boot died here"\n'
            'fi\n')
os.chmod(fake_jc, 0o755)
fake_jc2 = os.path.join(td, "fake-journalctl-2")
with open(fake_jc2, "w", encoding="utf-8") as f:
    f.write('#!/bin/sh\n'
            'if [ "$2" = "-1" ]; then\n'
            '  printf \'{"__BOOT_ID":"' + BOOTID_FAKE + '"}\\n\'\n'
            'else\n'
            '  echo "2026-12-06T03:16:02+00:00 raspi-mesh kernel: boot died here"\n'
            'fi\n')
os.chmod(fake_jc2, 0o755)
# The fake above speaks the real systemd 257 dialect (`_BOOT_ID`, one underscore);
# the unit test below pins that the probe understands it. Import happens here and
# the module reads BJS_JOURNALCTL at import time, so the environment is set first.
sys.path.insert(0, os.path.dirname(os.path.abspath(snap_src)))
os.environ.update(BJS_JOURNALCTL=fake_jc, BJS_OUT_DIR=os.path.join(td, "probe-only"))
import importlib
bjs = importlib.import_module("boot-journal-snapshot")
pid_1 = bjs.previous_boot_id().lower()
os.environ["BJS_JOURNALCTL"] = fake_jc2      # same output, `__BOOT_ID` spelling
importlib.reload(bjs)
pid_2 = bjs.previous_boot_id().lower()
check("t18 the probe reads the boot id in either spelling (systemd 257 prints _BOOT_ID)",
      pid_1.endswith("cafe" + "0" * 40) and pid_2 == BOOTID_FAKE,
      f"{pid_1} vs {pid_2}")
del os.environ["BJS_JOURNALCTL"], os.environ["BJS_OUT_DIR"]   # the loop below sets its own
sticks = os.path.join(td, "stick", "boots")
env = dict(os.environ, BJS_OUT_DIR=sticks, BJS_JOURNALCTL=fake_jc, BJS_KEEP="2")
rc_away = subprocess.run([sys.executable, snap_src], env=env,
                         capture_output=True, text=True)
check("t18 stick away (nofail boot): exit 0, nothing created, nothing lost",
      rc_away.returncode == 0 and not os.path.exists(sticks),
      (rc_away.stderr or "")[:200])
os.makedirs(os.path.dirname(sticks))   # the mount point: absent = stick away
for i in range(3):
    rc_s = subprocess.run([sys.executable, snap_src], env=env,
                          capture_output=True, text=True)
    check(f"t18 snapshot run {i + 1} exits 0", rc_s.returncode == 0,
          (rc_s.stderr or rc_s.stdout)[:300])
snaps = sorted(f for f in glob.glob(os.path.join(sticks, "boot-*.log"))
                   if re.match(r"^boot-[0-9a-f]{12}\.log$", os.path.basename(f)))
check("t18 the previous boot's journal lands on the stick, pruned to KEEP",
      len(snaps) == 2 and "boot died here" in open(snaps[0]).read(),
      str(snaps))
check("t18 pruning never eats the counter file (glob boot-*.log would match it)",
      os.path.isfile(os.path.join(sticks, "boot-list.log")),
      "boot-list.log was pruned away")
listing = open(os.path.join(sticks, "boot-list.log"), encoding="utf-8").read().splitlines()
check("t18 every boot gets one counter line on the stick (boot id + snapshot name)",
      len(listing) == 3 and all(re.match(r"^\d{10} boot=\S+ snapshot=boot-\w{12}\.log$",
                                         ln) for ln in listing),
      json.dumps(listing))

# ------------------------------------------- t19 the deploy artifacts carry the plan
deploy = os.path.join(os.path.dirname(HERE), "deploy")
if not os.path.isdir(deploy):
    deploy = os.path.join(HERE, "deploy")
jn = open(os.path.join(deploy, "journald-99-meshbox.conf"), encoding="utf-8").read()
check("t19 the journald drop-in undoes RPi OS volatile storage and caps the store",
      "SyncIntervalSec=30s" in jn and "Compress=no" in jn
      and "SystemMaxUse=" in jn and "SystemKeepFree=" in jn
      and "Storage=persistent" in jn, jn[-200:])
mo = open(os.path.join(deploy, "systemd-var-log-piupsmonitor-logs-mount-10-data-ordered.conf"),
          encoding="utf-8").read()
check("t19 the stick mount moves to data=ordered (full option list, fstab agrees)",
      "Options=noatime,data=ordered,nofail" in mo
      and "data=ordered" in open(os.path.join(deploy, "etc-fstab"), encoding="utf-8").read(),
      mo[-200:])
su = open(os.path.join(deploy, "boot-journal-snapshot.service"), encoding="utf-8").read()
check("t19 the snapshot unit waits for stick and journal, and is a oneshot",
      "After=var-log-piupsmonitor-logs.mount" in su
      and "Wants=var-log-piupsmonitor-logs.mount" in su
      and "Type=oneshot" in su and "boot-journal-snapshot.py" in su, su)

print(f"\nF39: {len(PASS)} checks passed")
shutil.rmtree(td, ignore_errors=True)
