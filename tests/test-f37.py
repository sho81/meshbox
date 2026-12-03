#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""F37 regression suite — reboot policy (reboot.json + marker + "never a shutdown").

  t1  kernel_version_key: numeric order, flavour suffix, junk sorts first
  t2  installed_kernels: newest last, files ignored, missing dir -> []
  t3  running_kernel_release: explicit value wins, empty falls back to the host
  t4  root_free_mb / boot_id read the real thing, None/"" when unreadable
  t5  box-config overlay: thresholds + "window" string, junk -> defaults, dry-run
      is the default, net_heal.reboot_as_last_resort is opt-in
  t6  window_label / next_window_start arithmetic (same day before/after 03:15)
  t7  reboot_window_open: inside, tolerance band, missed window is NOT made up
  t8  reboot_blockers: healthy -> [], every gate has its own blocker
  t9  an unreadable measurement blocks the reboot, it never authorises one
  t10 budget: min_interval_h, max_per_week, entries older than 7 d do not count
  t11 reboot_cmd_safe: only a plain reboot passes (systemctl poweroff / shutdown -r
      / injected ";poweroff" all fail)
  t12 REBOOT_CMD itself passes the validator and systemctl is not on the F36 list
  t13 reboot_execute refuses an unsafe command (-1) without touching anything
  t14 dry-run: announced, but no marker, no command, no state entry
  t15 budget blocks the execution (-4) before a marker is written
  t16 armed run: marker written first, exactly sudo -n systemctl reboot, entry kept
  t17 missing systemctl binary -> -2, no state entry
  t18 reboot_policy disabled -> None and nothing written
  t19 pending detection: installed > running, pending_since stays put
  t20 pending clears when the running kernel is the installed one
  t21 outside the window: pending is reported, next window named, nothing reboots
  t22 inside the window with green gates: exactly one request, reason names the kernel
  t23 blocked gates: no request, blockers recorded, decision logged once
  t24 the blocker line repeats at most once per hour
  t25 a new boot paired with our marker -> entry with the marker's kind, marker gone
  t26 a new boot without a marker -> "unexpected" (and the tag shouts)
  t27 a stale marker is dropped and does not excuse a later boot
  t28 the same boot_id twice does not report a boot again
  t29 state: round-trip, atomic, missing/corrupt file tolerated
  t30 ok-line tag: pending / blocked / after a reboot / nothing
  t31 page: "Reboot policy" section, pending line, red unexpected boot, absent off
  t32 ladder rung 4: opt-in, dry-run passthrough, one reboot per episode, F36 intact
  t33 net-heal state resets episode_reboots on recovery
  t34 repo scan: no shutdown command anywhere, sudoers artifact denies all three
  t35 the budget entry is on disk before the command - a shutdown that kills the
      process must not leave the next boot with an empty budget (DK0MAV loop)
  t36 a reboot that does not change the running kernel is never repeated
  t37 the attempt record follows the boot and clears with the right kernel
  t38 a dry-run leaves no attempt behind and is not judged an ineffective reboot
  t39 a reserved address is a hard prerequisite for any reboot
  t40 boot pairing survives a clock that was not set yet (no RTC)

Run:  python3 test-f37.py [engine-path]
Defaults resolve for both the repo root and the flat staging layout.

Host-independent on purpose (F36 lesson): no nmcli, no systemctl, no /lib/modules
and no reboot is required - kernels, boot ids and the sudo call are all stubbed.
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

td = tempfile.mkdtemp(prefix="f37-")

SUN = datetime(2026, 12, 6, 3, 20, tzinfo=timezone.utc)      # a Sunday, 5 min in
OLD_K, NEW_K = "6.18.50+rpt-rpi-v8", "6.18.60+rpt-rpi-v8"

CFG = dict(mn.REBOOT_DEFAULTS)
CFG.update({"dry_run": False, "window_dow": 6, "window_hm": (3, 15),
            "window_tolerance_min": 90, "max_per_week": 1, "min_interval_h": 20,
            "bat_min_mv": 3800, "soc_max_c": 70, "min_free_mb": 150,
            "max_stale_s": 120, "mark_keep_min": 1440,
            "reserved_v4": "192.168.2.195"})


def nets_with_v4(v4=True, iface="wlan0"):
    """Minimal network_info()-shaped snapshot (same helper as the F36 suite)."""
    return {"ifaces": [{"iface": "eth0", "state": "UP", "mac": "b8:27:eb:ea:61:d8",
                        "v4": [{"addr": "192.168.3.10", "prefix": 24}], "v6": [],
                        "default": False},
                       {"iface": iface, "state": "UP", "mac": "b8:27:eb:bf:34:8d",
                        "v4": ([{"addr": "192.168.2.195", "prefix": 24}] if v4 else []),
                        "v6": [], "default": True}],
            "default": {"gateway": "192.168.2.1", "dev": iface}, "statics": []}


UPS = {"stale_s": 5, "volts": {"U_Bat": 4191, "I_Rasp": 715}}
TEMPS = [{"source": "SoC", "c": 45.0}]


def modules_dir(*versions):
    d = tempfile.mkdtemp(prefix="f37-mod-", dir=td)
    for v in versions:
        os.makedirs(os.path.join(d, v))
    return d


_boot_no = [0]


def boot_files(boot_id="boot-A", uptime_s=600.0):
    """Fake boot_id + /proc/uptime so the boot time is fully controlled. Every call
    gets its own pair of files - a shared path would silently change the boot id of
    the tests that ran before it."""
    _boot_no[0] += 1
    n = _boot_no[0]
    bid = os.path.join(td, f"boot_id-{n}")
    with open(bid, "w", encoding="ascii") as f:
        f.write(boot_id + "\n")
    up = os.path.join(td, f"uptime-{n}")
    with open(up, "w", encoding="ascii") as f:
        f.write(f"{uptime_s} {uptime_s}\n")
    return bid, up


class Rebooter:
    """Records the requests the policy/ladder sends, returns 0 = requested."""

    def __init__(self, rc=0):
        self.rc = rc
        self.calls = []

    def __call__(self, reason, dry_run=None, kind="policy", rescue=None):
        self.calls.append({"reason": reason, "dry_run": dry_run, "kind": kind,
                           "rescue": rescue})
        return self.rc


class FakeCompleted:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


class FakeSubprocess:
    """Stands in for subprocess inside the engine module only. die=True simulates
    the process being killed by the shutdown while systemctl reboot is running."""

    SubprocessError = subprocess.SubprocessError   # the engine catches it by name

    def __init__(self, rc=0, fail=False, die=False):
        self.rc, self.fail, self.die, self.calls = rc, fail, die, []

    def run(self, argv, **kw):
        self.calls.append(list(argv))
        if self.die:
            raise SystemExit(0)         # SIGTERM/SIGKILL from systemd-shutdown
        if self.fail:
            raise OSError("boom")
        return FakeCompleted(self.rc)


class Clock(datetime):
    """datetime for the module under test: .now() is fixed, everything else real."""

    _now = None

    @classmethod
    def now(cls, tz=None):
        return cls._now if tz is None else cls._now.astimezone(tz)


def fixed_clock(mn_mod, dt):
    """Pin the module's datetime.now() to dt (the reboot path stamps its own clock)."""
    old = mn_mod.datetime
    Clock._now = dt
    mn_mod.datetime = Clock

    def restore():
        mn_mod.datetime = old
    return restore


def armed(mn_mod, rc=0, tool="/usr/bin/systemctl", boot="boot-A", fail=False,
          die=False):
    """Stub the command runner, the tool lookup and the boot id of the module under
    test. Returns (subprocess stub, cleanup). The boot id stub only answers the
    no-argument call that reboot_execute makes - the policy's explicit file path
    still reads the real (fake) file, so both sides of the pairing are testable."""
    fake = FakeSubprocess(rc=rc, fail=fail, die=die)
    old = (mn_mod.subprocess, mn_mod._net_heal_tool, mn_mod.boot_id)
    real_bid = old[2]
    mn_mod.subprocess = fake
    mn_mod._net_heal_tool = lambda name: tool
    mn_mod.boot_id = lambda path="", _orig=real_bid: _orig(path) if path else boot

    def cleanup():
        mn_mod.subprocess, mn_mod._net_heal_tool, mn_mod.boot_id = old
    return fake, cleanup


def log_lines(mn_mod):
    """Capture log() output of the module under test."""
    out = []
    old = mn_mod.log

    def cap(msg):
        out.append(str(msg))
    mn_mod.log = cap

    def restore():
        mn_mod.log = old
    log_lines.restore = restore
    return out, restore


# ------------------------------------------------------------- t1 kernel versions
check("t1 newest kernel wins over an older one, flavour suffix included",
      mn.kernel_version_key(NEW_K) > mn.kernel_version_key(OLD_K)
      and mn.kernel_version_key("6.19.0+x") > mn.kernel_version_key("6.18.600+x"),
      str(mn.kernel_version_key("6.19.0+x")))
check("t1 junk sorts before any real release",
      mn.kernel_version_key(OLD_K) > mn.kernel_version_key("junk")
      and mn.kernel_version_key(OLD_K) > mn.kernel_version_key(""))
check("t1 a plain number list orders numerically, not as text",
      [max(["6.9.0", "6.10.0", "6.11.0"], key=mn.kernel_version_key)] == ["6.11.0"])

# ---------------------------------------------------------- t2 installed kernels
mods = modules_dir(OLD_K, NEW_K, "6.9.0+x")
check("t2 installed_kernels lists them oldest first (newest decides)",
      mn.installed_kernels(mods) == ["6.9.0+x", OLD_K, NEW_K],
      str(mn.installed_kernels(mods)))
open(os.path.join(mods, "not-a-kernel"), "w").close()
check("t2 files in /lib/modules are ignored",
      NEW_K == mn.installed_kernels(mods)[-1])
check("t2 missing /lib/modules -> [] (no pending decision possible)",
      mn.installed_kernels(os.path.join(td, "nope")) == [])

# -------------------------------------------------------- t3 running kernel
check("t3 explicit release wins, empty falls back to the host kernel",
      mn.running_kernel_release(OLD_K) == OLD_K
      and mn.running_kernel_release("") == os.uname().release
      and mn.running_kernel_release(None) == os.uname().release)

# ------------------------------------------------- t4 free space and boot id
check("t4 root_free_mb is a plausible MiB number, None for a bad mount",
      isinstance(mn.root_free_mb("/"), int) and mn.root_free_mb("/") > 0
      and mn.root_free_mb(os.path.join(td, "nope")) is None,
      str(mn.root_free_mb("/")))
bid_f, up_f = boot_files("boot-A", 600.0)
check("t4 boot_id reads the file, missing file reads as empty",
      mn.boot_id(bid_f) == "boot-A" and mn.boot_id(os.path.join(td, "no-id")) == "")

# --------------------------------------------------------------- t5 box-config
def engine_with_cfg(cfg_block):
    d = os.path.join(td, "cfg-" + str(len(os.listdir(td))))
    os.makedirs(d, exist_ok=True)
    shutil.copy(ENGINE, os.path.join(d, "mesh-neighbors.py"))
    if cfg_block is not None:
        with open(os.path.join(d, "box-config.json"), "w", encoding="utf-8") as f:
            json.dump(cfg_block, f)
    return load_engine(os.path.join(d, "mesh-neighbors.py"),
                       alias="mn_ov" + str(abs(hash(str(cfg_block)))))


ov = engine_with_cfg({"reboot": {"dry_run": False, "window": "Sun 03:15",
                                 "max_per_week": 2, "min_interval_h": 6,
                                 "bat_min_mv": 4000, "soc_max_c": 60,
                                 "min_free_mb": 200, "max_stale_s": 60},
                      "net_heal": {"reboot_as_last_resort": True,
                                   "max_reboots_per_episode": 2}})
check("t5 overlay: thresholds and the window string are parsed",
      ov.REBOOT["dry_run"] is False and ov.REBOOT["window_dow"] == 6
      and ov.REBOOT["window_hm"] == (3, 15) and ov.REBOOT["max_per_week"] == 2
      and ov.REBOOT["min_interval_h"] == 6 and ov.REBOOT["bat_min_mv"] == 4000
      and ov.NET_HEAL["reboot_as_last_resort"] is True
      and ov.NET_HEAL["max_reboots_per_episode"] == 2, json.dumps(ov.REBOOT))
ov_bad = engine_with_cfg({"reboot": {"dry_run": "yes", "max_per_week": 0,
                                     "min_interval_h": -3, "window": "Sundae 99:99",
                                     "bat_min_mv": "full"},
                          "net_heal": {"reboot_as_last_resort": "sure"}})
check("t5 junk falls back to the defaults, including a nonsense window",
      ov_bad.REBOOT == mn.REBOOT_DEFAULTS
      and ov_bad.NET_HEAL["reboot_as_last_resort"] is False, json.dumps(ov_bad.REBOOT))
check("t5 shipped defaults are safe: dry-run on, last-resort reboot off",
      mn.REBOOT["dry_run"] is True and mn.REBOOT["enable"] is True
      and mn.NET_HEAL["reboot_as_last_resort"] is False
      and mn.NET_HEAL["max_reboots_per_episode"] == 1, json.dumps(mn.REBOOT))
ov_off = engine_with_cfg({"reboot": {"enable": False}})
check("t5 \"enable\": false switches the whole policy off",
      ov_off.REBOOT["enable"] is False)

# ------------------------------------------------------- t6 window label + start
check("t6 window label reads as configured",
      mn.window_label(CFG) == "Sun 03:15 UTC", mn.window_label(CFG))
check("t6 next window: Sunday 03:00 -> same day, Sunday 04:00 -> next Sunday",
      mn.next_window_start(datetime(2026, 12, 6, 3, 0, tzinfo=timezone.utc), CFG)
      == datetime(2026, 12, 6, 3, 15, tzinfo=timezone.utc)
      and mn.next_window_start(datetime(2026, 12, 6, 4, 0, tzinfo=timezone.utc), CFG)
      == datetime(2026, 12, 13, 3, 15, tzinfo=timezone.utc),
      str(mn.next_window_start(datetime(2026, 12, 6, 4, 0, tzinfo=timezone.utc), CFG)))
check("t6 from a Wednesday the window is 4 days away",
      mn.next_window_start(datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc), CFG)
      == datetime(2026, 12, 6, 3, 15, tzinfo=timezone.utc))
check("t6 last_window_start: the Sunday just past, not the one before it",
      mn.last_window_start(datetime(2026, 12, 6, 4, 46, tzinfo=timezone.utc), CFG)
      == datetime(2026, 12, 6, 3, 15, tzinfo=timezone.utc)
      and mn.last_window_start(datetime(2026, 12, 6, 3, 0, tzinfo=timezone.utc), CFG)
      == datetime(2026, 11, 29, 3, 15, tzinfo=timezone.utc),
      str(mn.last_window_start(datetime(2026, 12, 6, 3, 0, tzinfo=timezone.utc), CFG)))

# ------------------------------------------------------------- t7 window open
check("t7 open at the start and inside the tolerance band",
      mn.reboot_window_open(datetime(2026, 12, 6, 3, 15, tzinfo=timezone.utc), CFG)
      and mn.reboot_window_open(datetime(2026, 12, 6, 4, 40, tzinfo=timezone.utc), CFG))
check("t7 closed before the start and after the band",
      not mn.reboot_window_open(datetime(2026, 12, 6, 3, 10, tzinfo=timezone.utc), CFG)
      and not mn.reboot_window_open(datetime(2026, 12, 6, 4, 46, tzinfo=timezone.utc),
                                    CFG))
check("t7 a missed window is not made up on the next weekday",
      not mn.reboot_window_open(datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc), CFG)
      and not mn.reboot_window_open(datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc),
                                    CFG))

# ---------------------------------------------------------------- t8 gate checks
check("t8 a healthy box has no blocker at all",
      mn.reboot_blockers(nets_with_v4(True), UPS, TEMPS, SUN, CFG,
                         {"down_runs": 0}, free_mb=1500) == [],
      str(mn.reboot_blockers(nets_with_v4(True), UPS, TEMPS, SUN, CFG,
                             {"down_runs": 0}, free_mb=1500)))
b = mn.reboot_blockers(nets_with_v4(False), UPS, TEMPS, SUN, CFG, {"down_runs": 0},
                       free_mb=1500)
check("t8 interface without IPv4 blocks a planned reboot",
      any("wlan0" in x for x in b), str(b))
b = mn.reboot_blockers(nets_with_v4(True), UPS, TEMPS, SUN, CFG, {"down_runs": 7},
                       free_mb=1500)
check("t8 a running self-heal episode blocks a planned reboot",
      any("net-heal" in x for x in b), str(b))
b = mn.reboot_blockers(nets_with_v4(True), {"stale_s": 5, "volts": {"U_Bat": 3610}},
                       TEMPS, SUN, CFG, {"down_runs": 0}, free_mb=1500)
check("t8 a sagging battery blocks it (a reboot draws the boot peak)",
      any("3610" in x for x in b), str(b))
b = mn.reboot_blockers(nets_with_v4(True), {"stale_s": 900, "volts": {"U_Bat": 4191}},
                       TEMPS, SUN, CFG, {"down_runs": 0}, free_mb=1500)
check("t8 a stale piups log blocks it (the reading may be history)",
      any("900" in x for x in b), str(b))
b = mn.reboot_blockers(nets_with_v4(True), UPS, [{"source": "SoC", "c": 79.5}], SUN,
                       CFG, {"down_runs": 0}, free_mb=1500)
check("t8 a hot SoC blocks it", any("79.5" in x for x in b), str(b))
b = mn.reboot_blockers(nets_with_v4(True), UPS, TEMPS, SUN, CFG, {"down_runs": 0},
                       free_mb=40)
check("t8 a full root filesystem blocks it", any("40 MB" in x for x in b), str(b))

# ------------------------------------------------- t9 unreadable = wait, never go
old_free = mn.root_free_mb
mn.root_free_mb = lambda mount="/": None
b = mn.reboot_blockers(nets_with_v4(True), None, [], SUN, CFG, {"down_runs": 0})
mn.root_free_mb = old_free
check("t9 unreadable UPS, no temperature and unknown free space all block",
      len(b) == 3 and any("piups" in x for x in b) and any("temperature" in x for x in b)
      and any("free space" in x for x in b), str(b))
b = mn.reboot_blockers(nets_with_v4(True), {"stale_s": None, "volts": {}}, TEMPS, SUN,
                       CFG, {"down_runs": 0}, free_mb=1500)
check("t9 missing U_Bat / non-numeric log age block instead of passing",
      any("U_Bat" in x for x in b) and any("piups" in x for x in b), str(b))

# ------------------------------------------------------------------- t10 budget
st_b = {"reboots": [{"at_epoch": int((SUN - timedelta(hours=5)).timestamp())}]}
check("t10 min_interval_h blocks a second reboot",
      any("min to go" in x for x in mn.reboot_budget_blockers(st_b, SUN, CFG)),
      str(mn.reboot_budget_blockers(st_b, SUN, CFG)))
st_w = {"reboots": [{"at_epoch": int((SUN - timedelta(hours=21)).timestamp())},
                    {"at_epoch": int((SUN - timedelta(days=3)).timestamp())}]}
check("t10 max_per_week counts the rolling 7 days",
      any("2/1" in x for x in mn.reboot_budget_blockers(st_w, SUN, CFG)),
      str(mn.reboot_budget_blockers(st_w, SUN, CFG)))
st_old = {"reboots": [{"at_epoch": int((SUN - timedelta(days=9)).timestamp())}]}
check("t10 reboots older than 7 days leave the budget",
      mn.reboot_budget_blockers(st_old, SUN, CFG) == [],
      str(mn.reboot_budget_blockers(st_old, SUN, CFG)))

# ------------------------------------------------------ t11 the never-shutdown rule
check("t11 a plain reboot passes",
      mn.reboot_cmd_safe(("systemctl", "reboot"))
      and mn.reboot_cmd_safe(["/usr/bin/systemctl", "reboot"])
      and mn.reboot_cmd_safe(("reboot",)))
check("t11 systemctl poweroff/halt is refused (right word, wrong verb)",
      not mn.reboot_cmd_safe(("systemctl", "poweroff"))
      and not mn.reboot_cmd_safe(("systemctl", "halt"))
      and not mn.reboot_cmd_safe(["/usr/bin/systemctl", "poweroff"]))
check("t11 shutdown is refused even with -r (a reboot request is still a shutdown)",
      not mn.reboot_cmd_safe(("shutdown", "-r", "+1"))
      and not mn.reboot_cmd_safe(("sudo", "shutdown", "-h", "now"))
      and not mn.reboot_cmd_safe(("/usr/sbin/poweroff",))
      and not mn.reboot_cmd_safe(("/usr/sbin/halt",)))
check("t11 shell metacharacters cannot smuggle a shutdown past the validator",
      not mn.reboot_cmd_safe(("systemctl", "reboot;poweroff"))
      and not mn.reboot_cmd_safe(("systemctl", "reboot|halt"))
      and not mn.reboot_cmd_safe(("systemctl",))
      and not mn.reboot_cmd_safe(()) and not mn.reboot_cmd_safe(None)
      and not mn.reboot_cmd_safe(["systemctl", None]))

# ------------------------------------------------------------- t12 fixed command
check("t12 REBOOT_CMD is exactly the sanctioned reboot",
      mn.reboot_cmd_safe(mn.REBOOT_CMD) and list(mn.REBOOT_CMD) == ["systemctl", "reboot"],
      str(mn.REBOOT_CMD))
check("t12 systemctl is not on the F36 allowlist (that would open poweroff/halt)",
      "systemctl" not in mn.NET_HEAL_ALLOWED
      and not any(w in mn.NET_HEAL_ALLOWED for w in mn.REBOOT_FORBIDDEN_CMDS),
      str(mn.NET_HEAL_ALLOWED))

# ----------------------------------------------------- t13..t17 reboot_execute
exec_st = os.path.join(td, "exec-reboot.json")
exec_mk = os.path.join(td, "exec-marker.json")
check("t13 an unsafe command is refused with -1 and nothing is written",
      mn.reboot_execute("bad", kind="policy", cfg=CFG, path=exec_st,
                        marker_path=exec_mk, cmd=("systemctl", "poweroff")) == -1
      and not os.path.exists(exec_mk) and not os.path.exists(exec_st))
fake, undo = armed(mn)
rc = mn.reboot_execute("pending", cfg=dict(CFG, dry_run=True), path=exec_st,
                       marker_path=exec_mk)
check("t14 dry-run returns 0, runs no command, writes no marker and no entry",
      rc == 0 and not fake.calls and not os.path.exists(exec_mk)
      and not os.path.exists(exec_st), str(fake.calls))
undo()

st_full = {"reboots": [{"at_epoch": int((datetime.now(timezone.utc)
                                         - timedelta(hours=4)).timestamp())}]}
with open(exec_st, "w", encoding="utf-8") as f:
    json.dump(st_full, f)
fake, undo = armed(mn)
check("t15 the budget is enforced before a marker is written (-4)",
      mn.reboot_execute("pending", cfg=CFG, path=exec_st, marker_path=exec_mk) == -4
      and not fake.calls and not os.path.exists(exec_mk), str(fake.calls))
os.remove(exec_st)
undo()

fake, undo = armed(mn)
rc = mn.reboot_execute("pending kernel " + NEW_K, cfg=CFG, kind="policy",
                       path=exec_st, marker_path=exec_mk)
mk = mn.load_reboot_marker(exec_mk)
stx = mn.load_reboot_state(exec_st)
check("t16 armed reboot: marker first, exactly sudo -n systemctl reboot",
      rc == 0 and fake.calls == [["sudo", "-n", "/usr/bin/systemctl", "reboot"]],
      str(fake.calls))
check("t16 marker carries the intent and the boot it is leaving",
      mk.get("kind") == "policy" and NEW_K in str(mk.get("reason"))
      and mk.get("old_boot_id") == "boot-A" and isinstance(mk.get("at_epoch"), int),
      json.dumps(mk))
check("t16 the reboot is recorded in the state with its exit code",
      len(stx.get("reboots") or []) == 1 and stx["reboots"][0]["rc"] is None
      and stx.get("requested_at"), json.dumps(stx))
undo()
os.remove(exec_st)
os.remove(exec_mk)

fake, undo = armed(mn, tool=None)
check("t17 a box without systemctl: -2, and no reboot entry is kept",
      mn.reboot_execute("pending", cfg=CFG, path=exec_st, marker_path=exec_mk) == -2
      and not fake.calls and not (mn.load_reboot_state(exec_st).get("reboots")),
      str(fake.calls))
undo()
if os.path.exists(exec_mk):
    os.remove(exec_mk)
if os.path.exists(exec_st):
    os.remove(exec_st)

# ------------------------------------------------------------- t18 policy off
off_st = os.path.join(td, "off.json")
check("t18 disabled policy returns None and writes nothing",
      mn.reboot_policy(nets_with_v4(True), UPS, TEMPS, SUN, cfg=dict(CFG, enable=False),
                       path=off_st, marker_path=os.path.join(td, "off-marker.json"))
      is None and not os.path.exists(off_st))

# ----------------------------------------------------- t19..t20 pending detection
pol_st = os.path.join(td, "policy.json")
pol_mk = os.path.join(td, "policy-marker.json")
mods2 = modules_dir(OLD_K, NEW_K)
bid1, up1 = boot_files("boot-A", 600.0)
ARGS = dict(path=pol_st, marker_path=pol_mk, boot_id_file=bid1, uptime_file=up1,
            stat_file=os.path.join(td, "no-stat"), modules_dir=mods2, free_mb=1500)


def policy(now, running=OLD_K, cfg=None, net_heal=None, ups=None, temps=None,
           rebooter=None, **over):
    kw = dict(ARGS)
    kw.update(over)
    return mn.reboot_policy(nets_with_v4(True), ups if ups is not None else UPS,
                            temps if temps is not None else TEMPS, now,
                            net_heal=net_heal or {"down_runs": 0},
                            cfg=cfg or CFG, rebooter=rebooter or Rebooter(),
                            release=running, **kw)


st1 = policy(SUN)
check("t19 installed-but-unbooted kernel is pending, running/installed recorded",
      st1["pending_kernel"] == NEW_K and st1["running_kernel"] == OLD_K
      and st1["installed_kernel"] == NEW_K and st1["pending_since_epoch"],
      json.dumps(st1))
st2 = policy(SUN + timedelta(minutes=30))
check("t19 the pending clock keeps running (26 d of drift stay visible)",
      st2["pending_since_epoch"] == st1["pending_since_epoch"], json.dumps(st2))
check("t19 no pending when the running kernel is the installed one",
      policy(SUN, running=NEW_K)["pending_kernel"] is None)
st3 = policy(SUN + timedelta(minutes=31), running=NEW_K)
check("t20 pending clears in the state (kernel recorded, no pending marker)",
      st3["pending_kernel"] is None and st3["pending_since"] is None
      and st3["installed_kernel"] == NEW_K, json.dumps(st3))

# ------------------------------------------------------------ t21 outside window
wed = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
req = Rebooter()
st_w = policy(wed, rebooter=req)
check("t21 outside the window: pending reported, next window named, no request",
      req.calls == [] and st_w["window_open"] is False
      and st_w["next_window"] == "2026-12-06 03:15 UTC" and st_w["blockers"] == [],
      json.dumps(st_w))

# ------------------------------------------------------- t22 inside window, green
req = Rebooter()
lines, restore_log = log_lines(mn)
st_ok = policy(datetime(2026, 12, 6, 3, 20, tzinfo=timezone.utc), rebooter=req,
                 path=os.path.join(td, "t22.json"))
restore_log()
check("t22 inside the window with green gates: exactly one request",
      len(req.calls) == 1 and req.calls[0]["kind"] == "policy"
      and NEW_K in req.calls[0]["reason"] and st_ok["window_open"] is True
      and st_ok["blockers"] == [], json.dumps(req.calls))
check("t22 the decision is logged once, not per minute",
      sum(1 for l in lines if l.startswith("reboot: rebooting")) == 1, str(lines))

# --------------------------------------------------- t23 blocked: no request, logged
req = Rebooter()
lines, restore_log = log_lines(mn)
t23 = os.path.join(td, "t23.json")
st_b = policy(datetime(2026, 12, 6, 3, 20, tzinfo=timezone.utc), rebooter=req,
              ups={"stale_s": 5, "volts": {"U_Bat": 3500}}, path=t23)
st_b2 = policy(datetime(2026, 12, 6, 3, 25, tzinfo=timezone.utc), rebooter=req,
               ups={"stale_s": 5, "volts": {"U_Bat": 3500}}, path=t23)
restore_log()
check("t23 a red gate stops the request and is recorded in the state",
      req.calls == [] and any("3500" in x for x in st_b["blockers"]),
      json.dumps(st_b["blockers"]))
check("t23 the blocker line is written once for an unchanged decision",
      sum(1 for l in lines if "blocked:" in l) == 1, str(lines))

# -------------------------------------------------------- t24 hourly reminder only
req = Rebooter()
lines, restore_log = log_lines(mn)
for i in (0, 30, 61):
    policy(datetime(2026, 12, 6, 3, 20, tzinfo=timezone.utc) + timedelta(minutes=i),
           rebooter=req, ups={"stale_s": 5, "volts": {"U_Bat": 3500}},
           path=os.path.join(td, "t24.json"))
restore_log()
check("t24 a persistent blocker repeats at most once an hour",
      sum(1 for l in lines if "blocked:" in l) == 2, str(lines))

# ---------------------------------------------------- t25 boot paired with marker
mk_only = os.path.join(td, "pair-marker.json")
pair_st = os.path.join(td, "pair.json")
now_a = datetime(2026, 12, 6, 4, 0, tzinfo=timezone.utc)
bid_a, up_a = boot_files("boot-A", 3600.0)
mn.save_reboot_state({"last_boot_id": "boot-A", "reboots": []}, pair_st)
mn.save_reboot_marker({"at_epoch": int((now_a - timedelta(minutes=1)).timestamp()),
                       "at": "x", "kind": "net-heal", "reason": "wlan0 dead",
                       "old_boot_id": "boot-A"}, mk_only)
bid_b, up_b = boot_files("boot-B", 30.0)
st_pair = mn.reboot_policy(nets_with_v4(True), UPS, TEMPS, now_a,
                           net_heal={"down_runs": 0}, cfg=CFG, rebooter=Rebooter(),
                           path=pair_st, marker_path=mk_only, boot_id_file=bid_b,
                           uptime_file=up_b, stat_file=os.path.join(td, "no-stat"),
                           modules_dir=modules_dir(OLD_K), release=OLD_K, free_mb=900)
check("t25 a boot paired with our marker keeps its kind and reason",
      st_pair["reboots"][-1]["kind"] == "net-heal"
      and "wlan0 dead" in st_pair["reboots"][-1]["reason"]
      and st_pair["reboots"][-1]["observed"] is True, json.dumps(st_pair["reboots"]))
check("t25 the marker is consumed, the new boot id recorded",
      not os.path.exists(mk_only) and st_pair["last_boot_id"] == "boot-B",
      json.dumps(sorted(st_pair)))

# --------------------------------------------------- t26 boot without a marker
un_st = os.path.join(td, "un.json")
mn.save_reboot_state({"last_boot_id": "boot-B"}, un_st)
now_b = datetime(2026, 12, 6, 6, 0, tzinfo=timezone.utc)
bid_c, up_c = boot_files("boot-C", 120.0)
st_un = mn.reboot_policy(nets_with_v4(True), UPS, TEMPS, now_b,
                         net_heal={"down_runs": 0}, cfg=CFG, rebooter=Rebooter(),
                         path=un_st, marker_path=os.path.join(td, "gone-marker.json"),
                         boot_id_file=bid_c, uptime_file=up_c,
                         stat_file=os.path.join(td, "no-stat"),
                         modules_dir=modules_dir(OLD_K), release=OLD_K, free_mb=900)
check("t26 a boot we did not ask for is recorded as unexpected",
      st_un["reboots"][-1]["kind"] == "unexpected"
      and "marker" in st_un["reboots"][-1]["reason"], json.dumps(st_un["reboots"]))
check("t26 the ok-line tag reports it loudly",
      "BOOT UNEXPECTED" in (mn.reboot_tag(st_un, now_b, CFG) or ""),
      mn.reboot_tag(st_un, now_b, CFG) or "")

# --------------------------------------------------------- t27 stale marker
stale_st = os.path.join(td, "stale.json")
stale_mk = os.path.join(td, "stale-marker.json")
mn.save_reboot_state({"last_boot_id": "boot-C"}, stale_st)
mn.save_reboot_marker({"at_epoch": int((now_b - timedelta(hours=9)).timestamp()),
                       "at": "old", "kind": "policy", "reason": "long ago",
                       "old_boot_id": "boot-C"}, stale_mk)
bid_d, up_d = boot_files("boot-D", 60.0)
st_stale = mn.reboot_policy(nets_with_v4(True), UPS, TEMPS, now_b + timedelta(hours=1),
                            net_heal={"down_runs": 0}, cfg=CFG, rebooter=Rebooter(),
                            path=stale_st, marker_path=stale_mk, boot_id_file=bid_d,
                            uptime_file=up_d, stat_file=os.path.join(td, "no-stat"),
                            modules_dir=modules_dir(OLD_K), release=OLD_K, free_mb=900)
check("t27 a marker older than the boot gap does not excuse the boot",
      st_stale["reboots"][-1]["kind"] == "unexpected"
      and not os.path.exists(stale_mk), json.dumps(st_stale["reboots"]))

# ------------------------------------------------------ t28 same boot, no repeat
again = mn.reboot_policy(nets_with_v4(True), UPS, TEMPS,
                         now_b + timedelta(hours=2), net_heal={"down_runs": 0},
                         cfg=CFG, rebooter=Rebooter(), path=stale_st,
                         marker_path=stale_mk, boot_id_file=bid_d, uptime_file=up_d,
                         stat_file=os.path.join(td, "no-stat"),
                         modules_dir=modules_dir(OLD_K), release=OLD_K, free_mb=900)
check("t28 the same boot is not reported again",
      len(again["reboots"]) == len(st_stale["reboots"]),
      json.dumps(again["reboots"]))

# ------------------------------------------------------------- t29 state hygiene
rt_st = os.path.join(td, "roundtrip.json")
policy(SUN, path=rt_st)
check("t29 state round-trips as valid JSON with no .tmp left",
      isinstance(mn.load_reboot_state(rt_st), dict)
      and not os.path.exists(rt_st + ".tmp"))
with open(rt_st, "w", encoding="utf-8") as f:
    f.write("{ not json")
check("t29 a corrupt state file reads as empty (and is rewritten cleanly)",
      mn.load_reboot_state(rt_st) == {} and policy(SUN, path=rt_st)["reboots"] is not None)
check("t29 a missing state file is tolerated",
      mn.load_reboot_state(os.path.join(td, "no-state.json")) == {})

# ------------------------------------------------------------------ t30 ok-line
tag_pending = mn.reboot_tag(policy(SUN), SUN, CFG)
check("t30 tag shows the pending kernel, its age and the window",
      "reboot pending" in tag_pending and NEW_K in tag_pending
      and "window Sun 03:15 UTC" in tag_pending, tag_pending)
tag_wed = mn.reboot_tag(policy(wed), wed, CFG)
check("t30 outside the window the tag names the next window",
      "next window 2026-12-06 03:15 UTC" in tag_wed, tag_wed)
tag_dry = mn.reboot_tag(policy(SUN), SUN, dict(CFG, dry_run=True))
check("t30 dry-run mode is visible in the tag", "[dry-run]" in tag_dry, tag_dry)
fresh = policy(SUN, running=NEW_K)
fresh["reboots"] = [{"at_epoch": int((SUN - timedelta(minutes=9)).timestamp()),
                     "kind": "policy", "reason": "kernel"}]
check("t30 after a reboot the tag reports it, not a pending kernel",
      "reboot policy 9 m 00 s ago" in mn.reboot_tag(fresh, SUN, CFG),
      mn.reboot_tag(fresh, SUN, CFG))
quiet = dict(fresh, reboots=[])
check("t30 nothing pending and nothing recent -> no tag",
      mn.reboot_tag(quiet, SUN + timedelta(days=3), CFG) is None)

# ---------------------------------------------------------------- t31 page block
old_out = mn.HTML_OUT
out1 = os.path.join(td, "f37-page.html")
mn.HTML_OUT = out1
try:
    mn.write_html(rows=[], now_utc=SUN, nodes_ever={}, nets=nets_with_v4(True),
                  storages=[], reboot_st=policy(SUN))
    page = open(out1, encoding="utf-8").read()
    mn.write_html(rows=[], now_utc=SUN, nodes_ever={}, nets=nets_with_v4(True),
                  storages=[])
    plain = open(out1, encoding="utf-8").read()
finally:
    mn.HTML_OUT = old_out
check("t31 policy section appears after the network section, before storage",
      page.find('<h3>Network interfaces</h3>') < page.find("<h3>Reboot policy</h3>")
      < page.find("<h3>Storage</h3>"),
      str((page.find('<h3>Network interfaces</h3>'),
           page.find("<h3>Reboot policy</h3>"), page.find("<h3>Storage</h3>"))))
check("t31 the page names window, budget, mode and the pending kernel",
      "window Sun 03:15 UTC, max 1/week, min interval 20 h, mode dry-run" in page
      and "Reboot pending:" in page and NEW_K in page,
      page[page.find("<h3>Reboot policy</h3>"):][:700])
check("t31 an unexpected boot is shown in red",
      'style="color:#c33">unexpected' in mn.render_reboot_html(
          dict(policy(SUN), reboots=[{"at_epoch": int((SUN - timedelta(minutes=4))
                                                      .timestamp()),
                                      "kind": "unexpected", "reason": "power loss"}]),
          SUN, CFG))
check("t31 no reboot_st argument (older callers) renders without the section",
      "<h3>Reboot policy</h3>" not in plain)
check("t31 disabled policy (None) writes no block",
      mn.render_reboot_html(None, SUN, CFG) == "")

# --------------------------------------------- t32 ladder rung 4 (net-heal opt-in)
lad_st = os.path.join(td, "lad.json")
lad_nets = nets_with_v4(False)
CFG6 = {"iface": "wlan0", "after_min": 5, "cooldown_min": 10, "max_attempts": 6,
        "keep_min": 1440}


def ladder(i, cfg, rebooter, path):
    return mn.net_self_heal(lad_nets, SUN + timedelta(minutes=i), cfg=cfg,
                            runner=lambda argv: 0, rebooter=rebooter, path=path)


req = Rebooter()
st_l = None
for i in range(1, 61):
    st_l = ladder(i, CFG6, req, lad_st)
check("t32 with reboot_as_last_resort off the ladder ends at step 3 (F36 intact)",
      req.calls == [] and st_l["episode_attempts"] == 3
      and [a["label"] for a in st_l["attempts"]] == ["link bounce", "driver reload",
                                                     "wifi reconnect"],
      json.dumps(st_l["attempts"]))
CFG_R = dict(CFG6, reboot_as_last_resort=True, max_reboots_per_episode=1)
req = Rebooter()
lad_st2 = os.path.join(td, "lad2.json")
for i in range(1, 61):
    st_l2 = ladder(i, CFG_R, req, lad_st2)
check("t32 the fourth rung requests exactly one reboot per episode",
      len(req.calls) == 1 and req.calls[0]["kind"] == "net-heal"
      and "still without IPv4" in req.calls[0]["reason"], json.dumps(req.calls))
check("t32 the request is recorded as ladder step 4 in the net-heal state",
      st_l2["attempts"][-1]["label"] == "reboot" and st_l2["attempts"][-1]["step"] == 4
      and st_l2["episode_reboots"] == 1, json.dumps(st_l2["attempts"][-1]))
check("t32 dry_run from box-config is passed through to the request",
      ladder(1, dict(CFG_R, dry_run=True), Rebooter(), lad_st2) is not None)
req_dry = Rebooter()
for i in range(1, 61):
    ladder(i, dict(CFG_R, dry_run=True), req_dry, os.path.join(td, "lad3.json"))
check("t32 dry_run=True reaches the rebooter as dry_run=True",
      len(req_dry.calls) == 1 and req_dry.calls[0]["dry_run"] is True,
      json.dumps(req_dry.calls))

# ------------------------------------------------- t33 episode_reboots reset
back = mn.net_self_heal(nets_with_v4(True), SUN + timedelta(minutes=70), cfg=CFG_R,
                        runner=lambda argv: 0, rebooter=Rebooter(), path=lad_st2)
check("t33 recovery clears episode_reboots (next episode may reboot again)",
      back["episode_reboots"] == 0 and back["down_runs"] == 0, json.dumps(back))

# ------------------------------------------------- t35 budget survives the reboot
# DK0MAV, 2026-12-02: the budget entry was written after `systemctl reboot`, and
# the shutdown killed the process first - every boot then saw an empty budget and
# rebooted again. The entry has to be on disk before the command is started.
kill_st = os.path.join(td, "kill.json")
kill_mk = os.path.join(td, "kill-marker.json")
fake, undo = armed(mn, die=True)
restore_clock = fixed_clock(mn, SUN)
try:
    mn.reboot_execute("pending kernel " + NEW_K, cfg=CFG, path=kill_st,
                      marker_path=kill_mk)
except SystemExit:
    pass                                # the box went down mid-command, as in reality
finally:
    undo()
    restore_clock()
after = mn.load_reboot_state(kill_st)
check("t35 the budget entry is on disk even when the shutdown kills the process",
      len(after.get("reboots") or []) == 1 and fake.calls, json.dumps(after))
fake, undo = armed(mn)
restore_clock = fixed_clock(mn, SUN + timedelta(minutes=2))
try:
    rc2 = mn.reboot_execute("pending kernel " + NEW_K, cfg=CFG, path=kill_st,
                            marker_path=kill_mk)
finally:
    undo()
    restore_clock()
check("t35 the next boot inside the same window is stopped by the budget",
      rc2 == -4 and len(fake.calls) == 0, str(fake.calls))
for f in (kill_st, kill_mk):
    if os.path.exists(f):
        os.remove(f)

# ------------------------------------------------- t36 a reboot that changes nothing
ne_st = os.path.join(td, "noeffect.json")
ne_mk = os.path.join(td, "noeffect-marker.json")
bid_a1, up_a1 = boot_files("boot-A1", 600.0)
bid_a2, up_a2 = boot_files("boot-A2", 120.0)
mod_ab = modules_dir(OLD_K, NEW_K)
ne_args = dict(path=ne_st, marker_path=ne_mk, stat_file=os.path.join(td, "no-stat"),
               modules_dir=mod_ab, free_mb=900, net_heal={"down_runs": 0}, cfg=CFG)
fake, undo = armed(mn, boot="boot-A1")
restore_clock = fixed_clock(mn, SUN)

def exec_rebooter(reason, dry_run=None, kind="policy", rescue=None):
    return mn.reboot_execute(reason, dry_run=dry_run, kind=kind, cfg=CFG,
                             path=ne_st, marker_path=ne_mk)

try:
    # run 1: window open, gates green -> real request through reboot_execute
    st_ne1 = mn.reboot_policy(nets_with_v4(True), UPS, TEMPS, SUN,
                              rebooter=exec_rebooter, boot_id_file=bid_a1,
                              uptime_file=up_a1, release=OLD_K, **ne_args)
    # run 2: a new boot, and it still runs the old kernel (the boot side did not
    # pick the new one up) - that is the DK0MAV loop
    st_ne2 = mn.reboot_policy(nets_with_v4(True), UPS, TEMPS, SUN + timedelta(minutes=2),
                              rebooter=exec_rebooter, boot_id_file=bid_a2,
                              uptime_file=up_a2, release=OLD_K, **ne_args)
    # run 3: still inside the window, everything green - and nothing may reboot
    st_ne3 = mn.reboot_policy(nets_with_v4(True), UPS, TEMPS, SUN + timedelta(minutes=3),
                              rebooter=exec_rebooter, boot_id_file=bid_a2,
                              uptime_file=up_a2, release=OLD_K, **ne_args)
finally:
    undo()
    restore_clock()
check("t36 the first boot after an ineffective reboot is recorded, budget intact",
      len(fake.calls) == 1 and len(st_ne2["reboots"]) == 1
      and st_ne2["reboots"][0].get("observed") is True, json.dumps(st_ne2["reboots"]))
check("t36 an ineffective reboot is named as such in the state",
      st_ne2.get("reboot_no_effect") == NEW_K, json.dumps(sorted(st_ne2)))
check("t36 no further reboot, and the blocker says a human is needed",
      len(fake.calls) == 1 and any("changed nothing" in b for b in st_ne3["blockers"]),
      json.dumps(st_ne3["blockers"]))
check("t36 the pending kernel stays visible (the problem is not denied)",
      st_ne3["pending_kernel"] == NEW_K and st_ne3["running_kernel"] == OLD_K)

# ------------------------------------------- t37 the attempt record follows the boot
check("t37 the attempt record names the kernel and the running one at the time",
      isinstance(st_ne1.get("reboot_attempt"), dict)
      and st_ne1["reboot_attempt"]["kernel"] == NEW_K
      and st_ne1["reboot_attempt"]["running"] == OLD_K,
      json.dumps(st_ne1.get("reboot_attempt")))
ne_clean = dict(st_ne3)
check("t37 with the right kernel running the block is cleared",
      mn.reboot_policy(nets_with_v4(True), UPS, TEMPS, SUN + timedelta(minutes=5),
                       rebooter=exec_rebooter, boot_id_file=bid_a2,
                       uptime_file=up_a2, release=NEW_K,
                       **dict(ne_args, path=os.path.join(td, "clean.json")))
      .get("reboot_no_effect") is None)

# ------------------------------------------------- t38 a dry-run leaves no attempt
dry_st = os.path.join(td, "dry.json")
bid_d1, up_d1 = boot_files("boot-D1", 600.0)
bid_d2, up_d2 = boot_files("boot-D2", 120.0)
dry_cfg = dict(CFG, dry_run=True)
dry_args = dict(path=dry_st, marker_path=os.path.join(td, "dry-marker.json"),
                stat_file=os.path.join(td, "no-stat"), modules_dir=mod_ab,
                free_mb=900, net_heal={"down_runs": 0}, cfg=dry_cfg)
fake, undo = armed(mn, boot="boot-D1")
restore_clock = fixed_clock(mn, SUN)
lines_dry, restore_log = log_lines(mn)
try:
    st_dry1 = mn.reboot_policy(nets_with_v4(True), UPS, TEMPS, SUN,
                               rebooter=mn.reboot_execute, boot_id_file=bid_d1,
                               uptime_file=up_d1, release=OLD_K, **dry_args)
    st_dry2 = mn.reboot_policy(nets_with_v4(True), UPS, TEMPS, SUN + timedelta(minutes=2),
                               rebooter=mn.reboot_execute, boot_id_file=bid_d2,
                               uptime_file=up_d2, release=OLD_K, **dry_args)
finally:
    undo()
    restore_clock()
    restore_log()
check("t38 the dry-run announces itself but sends no command",
      len(fake.calls) == 0 and any("DRY-RUN" in line for line in lines_dry),
      json.dumps(lines_dry[-3:]))
check("t38 a dry-run leaves no reboot attempt behind",
      st_dry1.get("reboot_attempt") is None and st_dry2.get("reboot_attempt") is None,
      json.dumps([st_dry1.get("reboot_attempt"), st_dry2.get("reboot_attempt")]))
check("t38 the boot after a dry-run is not judged an ineffective reboot",
      st_dry2.get("reboot_no_effect") is None
      and not any("changed nothing" in b for b in st_dry2["blockers"]),
      json.dumps(st_dry2["blockers"]))
for f in (dry_st, dry_st.replace(".json", "-marker.json")):
    if os.path.exists(f):
        os.remove(f)

# ------------------------------------------- t39 the reserved address is a must
check("t39 no address reservation is configured by default",
      mn.REBOOT_DEFAULTS.get("reserved_v4") == "")
check("t39 the snapshot's addresses are readable for the gate",
      mn.net_v4_addrs(nets_with_v4(True)) == ["192.168.2.195", "192.168.3.10"]
      or mn.net_v4_addrs(nets_with_v4(True)) == ["192.168.3.10", "192.168.2.195"],
      json.dumps(mn.net_v4_addrs(nets_with_v4(True))))
no_addr = dict(CFG, reserved_v4="")
b = mn.reboot_blockers(nets_with_v4(True), UPS, TEMPS, SUN, no_addr,
                       {"down_runs": 0}, 900)
check("t39 without a reservation the policy names the missing prerequisite",
      any("reserved address" in x for x in b), json.dumps(b))
other_addr = dict(CFG, reserved_v4="192.168.2.196")
b = mn.reboot_blockers(nets_with_v4(True), UPS, TEMPS, SUN, other_addr,
                       {"down_runs": 0}, 900)
check("t39 a reservation the box does not use stops the reboot too",
      any("192.168.2.196" in x for x in b), json.dumps(b))
check("t39 with the reserved address in use the gate is silent",
      not any("reserved" in x for x in mn.reboot_blockers(
          nets_with_v4(True), UPS, TEMPS, SUN, CFG, {"down_runs": 0}, 900)))
ex_st = os.path.join(td, "ex.json")
fake, undo = armed(mn)
LINES_EX, restore_log = log_lines(mn)
try:
    rc_ex = mn.reboot_execute("pending kernel " + NEW_K, cfg=no_addr, path=ex_st,
                              marker_path=os.path.join(td, "ex-marker.json"))
finally:
    undo()
    restore_log()
check("t39 even a direct request is refused without the reservation",
      rc_ex == -5 and fake.calls == [], f"rc={rc_ex} calls={fake.calls}")
check("t39 the refusal is the reason, not a silent skip",
      any("reserved_v4" in line for line in LINES_EX), json.dumps(LINES_EX))

# -------------------------------------------------------- t34 repo-wide scan
FORBIDDEN = ("poweroff", "halt", "shutdown")
# a quoted string that IS the command ("poweroff", "/usr/sbin/halt", "shutdown -h
# now"); prose like "never a shutdown" is not a command and stays untouched
QUOTED_RE = re.compile(r"['\"](?:/s?bin/|/usr/s?bin/)?(?:%s)(?:\s[^'\"]*)?['\"]"
                       % "|".join(FORBIDDEN))
SHELL_RE = re.compile(r"^\s*(?:sudo(?:\s+-\w+)*\s+)?(?:/s?bin/)?(?:%s)\b"
                      % "|".join(FORBIDDEN))
SCAN = ["mesh-neighbors.py", "mesh-keymap.py", "mesh-time-sync.py",
        "piups-log-relay.py"]
SCAN_DIRS = ["deploy", "web"]
targets = [p for p in SCAN if os.path.isfile(p)]
for d in SCAN_DIRS:
    for root, _dirs, files in os.walk(d):
        targets += [os.path.join(root, f) for f in files]
for extra in ("crontab",):
    if os.path.isfile(extra):
        targets.append(extra)
offenders = []
for path in targets:
    pat = QUOTED_RE if path.endswith(".py") else SHELL_RE
    try:
        text = open(path, encoding="utf-8", errors="replace").read()
    except OSError:
        continue
    for n, line in enumerate(text.splitlines(), 1):
        if pat.search(line) and "FORBIDDEN" not in line:
            offenders.append(f"{path}:{n}: {line.strip()[:70]}")
check("t34 no shutdown command in engine, deploy or web files",
      not offenders, " | ".join(offenders[:6]))
sudoers = os.path.join("deploy", "sudoers-meshbox-no-shutdown")
check("t34 the sudoers artifact denies all three commands and grants no shutdown",
      os.path.isfile(sudoers)
      and all("!" + p in open(sudoers, encoding="utf-8").read()
              for p in ("/usr/sbin/poweroff", "/usr/sbin/halt", "/usr/sbin/shutdown"))
      and "NOPASSWD" in open(sudoers, encoding="utf-8").read(), sudoers)
sysctl = os.path.join("deploy", "sysctl.d-95-meshbox-panic.conf")
sys_lines = [ln.strip() for ln in open(sysctl, encoding="utf-8").read().splitlines()
             if ln.strip() and not ln.lstrip().startswith("#")]
check("t34 the sysctl artifact reboots on a panic but never promotes an Oops",
      os.path.isfile(sysctl) and "kernel.panic = 10" in sys_lines
      and not any("panic_on_oops" in ln for ln in sys_lines), json.dumps(sys_lines))
check("t34 F39 rescue blocks automatic reboots, so a panic series is bounded",
      mn.boot_guard_blockers(None) == []
      and "rescue lock" in " ".join(mn.boot_guard_blockers({"at_epoch": 1, "boots": 3,
                                                            "span_s": 120})),
      json.dumps(mn.boot_guard_blockers({"at_epoch": 1, "boots": 3, "span_s": 120})))

# --------------------------------------------- t40 pairing that survives the clock
# No RTC on this box: right after a boot `now - uptime` can be *earlier* than the
# marker, and a planned reboot must not be blamed as an unexpected one because of it.
sk_st = os.path.join(td, "skew.json")
sk_mk = os.path.join(td, "skew-marker.json")
now_sk = SUN + timedelta(minutes=30)
at_sk = int((now_sk - timedelta(minutes=1)).timestamp())
mn.save_reboot_state({"last_boot_id": "boot-E", "reboots": [
    {"at": datetime.fromtimestamp(at_sk, timezone.utc).strftime(
        "%Y-%m-%d %H:%M:%S UTC"), "at_epoch": at_sk, "kind": "policy",
     "reason": "pending kernel " + NEW_K, "rc": None}]}, sk_st)
mn.save_reboot_marker({"at_epoch": at_sk, "at": "x", "kind": "policy",
                       "reason": "pending kernel " + NEW_K,
                       "old_boot_id": "boot-E"}, sk_mk)
bid_f, up_f = boot_files("boot-F", 3600.0)     # boot looks older than the marker
st_sk = mn.reboot_policy(nets_with_v4(True), UPS, TEMPS, now_sk,
                         net_heal={"down_runs": 0}, cfg=CFG, rebooter=Rebooter(),
                         path=sk_st, marker_path=sk_mk, boot_id_file=bid_f,
                         uptime_file=up_f, stat_file=os.path.join(td, "no-stat"),
                         modules_dir=modules_dir(OLD_K), release=OLD_K, free_mb=900)
check("t40 a fresh marker pairs even when the young clock says otherwise",
      len(st_sk["reboots"]) == 1 and st_sk["reboots"][0]["kind"] == "policy"
      and st_sk["reboots"][0].get("observed") is True, json.dumps(st_sk["reboots"]))
check("t40 that boot costs exactly one budget slot",
      len(st_sk["reboots"]) == 1
      and any("last reboot" in x for x in
              mn.reboot_budget_blockers(st_sk, now_sk + timedelta(minutes=1), CFG)),
      json.dumps(st_sk["reboots"]))

print(f"\nF37: {len(PASS)} checks passed")
shutil.rmtree(td, ignore_errors=True)
