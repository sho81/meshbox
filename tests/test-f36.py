#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""F36 regression suite — network self-heal (net-heal.json + page note).

  t1  net_iface_has_v4: with IPv4 / without / interface gone / empty snapshot
  t2  box-config overlay: thresholds applied, junk ignored, "iface": "" off
  t3  ladder argv: {iface} substituted, malformed cmds skipped
  t4  allowlist: a non-allowlisted binary is refused before anything runs
  t5  run_privileged: sudo -n + absolute path, exit codes, sleep in-process, missing
      tool -2 (tool lookup stubbed: a CI runner has no nmcli)
  t6  counting: four IPv4-less minutes do nothing, the fifth runs ladder step 1
  t7  cooldown: no second step inside the window, step 2 after it
  t8  escalation stops at the end of the ladder until the link comes back
  t9  recovery closes the episode (recovered_at, down_last_s, healed +1)
  t10 recovery without any attempt does not count as healed
  t11 state written for another iface starts a fresh record
  t12 missing / corrupt state file tolerated
  t13 unreadable iproute2 (no ifaces) neither counts nor acts
  t14 "iface": "" returns None and writes nothing
  t15 attempts trimmed to the keep window and to the newest 20
  t16 state file round-trip, atomic (no .tmp left behind)
  t17 page note: red outage + attempt lines, empty when healthy and idle
  t18 ok-line tag: down / recovered / nothing
  t19 full page: note inside the Network section, section order intact
  t20 ladder safety: every argv uses an allowlisted binary, only {iface} varies

Run:  python3 test-f36.py [engine-path]
Defaults resolve for both the repo root and the flat staging layout.
"""
import importlib.util
import json
import os
import shutil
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

NOW = datetime(2026, 11, 30, 21, 0, 0, tzinfo=timezone.utc)
CFG = {"iface": "wlan0", "after_min": 5, "cooldown_min": 10,
       "max_attempts": 6, "keep_min": 1440}

td = tempfile.mkdtemp(prefix="f36-")
STATE = os.path.join(td, "net-heal.json")


def nets_with_v4(v4=True, iface="wlan0", drop=False):
    """Minimal network_info()-shaped snapshot."""
    wl = {"iface": iface, "state": "UP", "mac": "b8:27:eb:bf:34:8d",
          "v4": ([{"addr": "192.168.2.195", "prefix": 24, "dynamic": True,
                   "lease_s": 3000}] if v4 else []),
          "v6": [], "default": True}
    return {"ifaces": ([] if drop else
                       [{"iface": "eth0", "state": "UP", "mac": "b8:27:eb:ea:61:d8",
                         "v4": [{"addr": "192.168.3.10", "prefix": 24}], "v6": [],
                         "default": False}, wl]),
            "default": {"gateway": "192.168.2.1", "dev": iface}, "statics": []}


class Runner:
    """Records the argv of every repair command, returns a fixed exit code."""

    def __init__(self, rc=0):
        self.rc = rc
        self.calls = []

    def __call__(self, argv):
        self.calls.append(list(argv))
        return self.rc


# ------------------------------------------------------------------ t1 basics
check("t1 IPv4 present / absent / interface gone / snapshot empty",
      mn.net_iface_has_v4(nets_with_v4(True), "wlan0")
      and not mn.net_iface_has_v4(nets_with_v4(False), "wlan0")
      and not mn.net_iface_has_v4(nets_with_v4(drop=True), "wlan0")
      and not mn.net_iface_has_v4({}, "wlan0"))

# ------------------------------------------------------ t2 overlay (box-config)
def engine_with_cfg(cfg_block):
    d = os.path.join(td, "cfg-" + str(len(os.listdir(td))))
    os.makedirs(d, exist_ok=True)
    shutil.copy(ENGINE, os.path.join(d, "mesh-neighbors.py"))
    if cfg_block is not None:
        with open(os.path.join(d, "box-config.json"), "w", encoding="utf-8") as f:
            json.dump(cfg_block, f)
    return load_engine(os.path.join(d, "mesh-neighbors.py"), alias="mn_ov" + str(abs(hash(str(cfg_block)))))


ov = engine_with_cfg({"net_heal": {"iface": "wlan1", "after_min": 2, "cooldown_min": 3,
                                   "max_attempts": 1, "keep_min": 60}})
check("t2 overlay applies every threshold",
      ov.NET_HEAL == {"iface": "wlan1", "after_min": 2, "cooldown_min": 3,
                      "max_attempts": 1, "keep_min": 60,
                      "reboot_as_last_resort": False, "max_reboots_per_episode": 1},
      json.dumps(ov.NET_HEAL))
ov_bad = engine_with_cfg({"net_heal": {"iface": 7, "after_min": 0, "cooldown_min": -5,
                                       "max_attempts": "two", "keep_min": 1}})
check("t2 junk values fall back to the defaults",
      ov_bad.NET_HEAL == mn.NET_HEAL_DEFAULTS, json.dumps(ov_bad.NET_HEAL))
ov_off = engine_with_cfg({"net_heal": {"iface": ""}})
check("t2 \"iface\": \"\" switches the feature off",
      ov_off.NET_HEAL["iface"] == "", json.dumps(ov_off.NET_HEAL))
check("t2 no config file at all keeps the DK0MAV defaults",
      mn.NET_HEAL == mn.NET_HEAL_DEFAULTS, json.dumps(mn.NET_HEAL))

# ----------------------------------------------------------------- t3 argv
cmds = mn.net_heal_cmds(mn.NET_HEAL_LADDER[1], "wlan0")
check("t3 {iface} substituted in every argument of a step",
      ["ip", "link", "set", "wlan0", "up"] in cmds and not any("{iface}" in a for c in cmds for a in c),
      str(cmds))
check("t3 malformed cmds entries are dropped, not executed",
      mn.net_heal_cmds(("x", [["ip", "ok"], "string", [], 5, ["ip", 7]]), "wlan0")
      == [["ip", "ok"]])

# ----------------------------------------------------------- t4/t5 privileges
calls_log = []
old_log = mn.log
mn.log = lambda m: calls_log.append(m)
check("t4 non-allowlisted binary refused (rc -1) without running anything",
      mn.run_privileged(["rm", "-rf", "/"]) == -1
      and any("refusing 'rm'" in m for m in calls_log))
check("t4 empty argv refused", mn.run_privileged([]) == -1 and mn.run_privileged(None) == -1)
calls_log.clear()

seen = []
real_run = mn.subprocess.run


class FakeCompleted:
    def __init__(self, rc, out="", err=""):
        self.returncode, self.stdout, self.stderr = rc, out, err


def fake_run_ok(argv, **kw):
    seen.append((argv, kw))
    return FakeCompleted(0)


def fake_run_fail(argv, **kw):
    seen.append((argv, kw))
    return FakeCompleted(3, err="nope")


# Tool lookup stubbed for the argv/exit-code checks: the CI runner has no nmcli
# (and no brcmfmac tooling), and a None there means -2 before anything is run —
# these checks are about the argv shape and the exit code, not about the host.
old_tool = mn._net_heal_tool
mn._net_heal_tool = lambda name: "/usr/bin/" + name
mn.subprocess.run = fake_run_ok
rc = mn.run_privileged(["ip", "link", "set", "wlan0", "down"], timeout=5)
path0 = seen[0][0][2] if seen else ""
check("t5 command goes through sudo -n with an absolute binary path",
      rc == 0 and seen[0][0][:3] == ["sudo", "-n", path0]
      and os.path.isabs(path0) and path0.endswith("/ip")
      and seen[0][0][3:] == ["link", "set", "wlan0", "down"] and seen[0][1].get("timeout") == 5,
      str(seen))
seen.clear()
mn.subprocess.run = fake_run_fail
rc_fail = mn.run_privileged(["nmcli", "con", "up", "id", "x"], timeout=5)
check("t5 a failing command returns its exit code and warns with its stderr",
      rc_fail == 3 and any("rc=3" in m and "nope" in m for m in calls_log), str(seen))
mn.subprocess.run = real_run
mn._net_heal_tool = lambda name: None
check("t5 allowlisted but missing binary -> -2 with a warning",
      mn.run_privileged(["modprobe", "brcmfmac"]) == -2
      and any("not found" in m for m in calls_log))
mn._net_heal_tool = old_tool
check("t5 real tool lookup resolves from NET_HEAL_TOOL_DIRS only",
      all(mn._net_heal_tool(t) in [os.path.join(d, t) for d in mn.NET_HEAL_TOOL_DIRS]
          for t in ("ip", "sh"))
      and mn._net_heal_tool("net-heal-no-such-tool") is None)
check("t5 sleep runs in-process (no subprocess), clamped to sane values",
      (seen.clear(), mn.run_privileged(["sleep", "0"]))[1] == 0 and not seen)
mn.log = old_log

# ------------------------------------------------- t6..t8 the watchdog ladder
st_p = os.path.join(td, "ladder.json")
r = Runner()
for i in range(1, 5):
    st = mn.net_self_heal(nets_with_v4(False), NOW + timedelta(minutes=i), cfg=CFG,
                          runner=r, path=st_p)
check("t6 four IPv4-less minutes: counted, nothing executed",
      st["down_runs"] == 4 and st["episode"] == 1 and not r.calls and st["down_since"],
      json.dumps(st))
st = mn.net_self_heal(nets_with_v4(False), NOW + timedelta(minutes=5), cfg=CFG,
                      runner=r, path=st_p)
check("t6 the fifth minute runs ladder step 1 (link bounce) on wlan0",
      len(r.calls) == 3 and r.calls[0] == ["ip", "link", "set", "wlan0", "down"]
      and r.calls[1] == ["sleep", "3"] and r.calls[2] == ["ip", "link", "set", "wlan0", "up"]
      and st["episode_attempts"] == 1 and st["attempts"][0]["step"] == 1
      and st["attempts"][0]["label"] == "link bounce" and st["attempts"][0]["ok"],
      json.dumps(st))
before = len(r.calls)
for i in (6, 7, 14):
    st = mn.net_self_heal(nets_with_v4(False), NOW + timedelta(minutes=i), cfg=CFG,
                          runner=r, path=st_p)
check("t7 inside the cooldown window nothing else runs",
      len(r.calls) == before and st["down_runs"] == 8 and st["episode_attempts"] == 1,
      json.dumps(st))
st = mn.net_self_heal(nets_with_v4(False), NOW + timedelta(minutes=15), cfg=CFG,
                      runner=r, path=st_p)
check("t7 after the cooldown step 2 runs: driver chain, full paths of modprobe args kept",
      any(c[:2] == ["modprobe", "-r"] and c[2] == "brcmfmac_cyw" for c in r.calls)
      and any(c[:2] == ["modprobe", "-r"] and c[2] == "brcmfmac_wcc" for c in r.calls)
      and [c for c in r.calls if c[:2] == ["modprobe", "-r"]] == [
          ["modprobe", "-r", "brcmfmac_cyw"], ["modprobe", "-r", "brcmfmac_wcc"],
          ["modprobe", "-r", "brcmfmac"], ["modprobe", "-r", "brcmutil"]]
      and [c for c in r.calls if c == ["modprobe", "brcmfmac"]] == [["modprobe", "brcmfmac"]]
      and st["episode_attempts"] == 2 and st["attempts"][1]["label"] == "driver reload",
      str(r.calls))
for i in (16, 25, 36, 50):
    st = mn.net_self_heal(nets_with_v4(False), NOW + timedelta(minutes=i), cfg=CFG,
                          runner=r, path=st_p)
check("t8 step 3 reconnects through NetworkManager, then the ladder is done",
      st["episode_attempts"] == 3 and st["attempts"][2]["label"] == "wifi reconnect"
      and ["nmcli", "device", "connect", "wlan0"] in r.calls, json.dumps(st["attempts"]))
n_after = len(r.calls)
for i in (60, 75, 90):
    st = mn.net_self_heal(nets_with_v4(False), NOW + timedelta(minutes=i), cfg=CFG,
                          runner=r, path=st_p)
check("t8 a finished ladder does not restart until the link comes back",
      len(r.calls) == n_after and st["down_runs"] == 16
      and st["episode_attempts"] == 3 and len(st["attempts"]) == 3, json.dumps(st))

# ---------------------------------------------------------- t9/t10 recovery
st = mn.net_self_heal(nets_with_v4(True), NOW + timedelta(minutes=91), cfg=CFG,
                      runner=r, path=st_p)
check("t9 recovery closes the episode: counters reset, healed counted",
      st["down_runs"] == 0 and st["down_since"] is None and st["episode_attempts"] == 0
      and st["recovered_at"].endswith("UTC") and st["down_last_s"] == 5400
      and st["healed"] == 1 and len(st["attempts"]) == 3, json.dumps(st))
st2 = mn.net_self_heal(nets_with_v4(True), NOW + timedelta(minutes=92), cfg=CFG,
                       runner=r, path=st_p)
check("t9b healthy runs keep reporting the recent attempts but stay quiet",
      st2["down_runs"] == 0 and st2["healed"] == 1, json.dumps(st2))
st_p2 = os.path.join(td, "noact.json")
r2 = Runner()
mn.net_self_heal(nets_with_v4(False), NOW, cfg=CFG, runner=r2, path=st_p2)
st3 = mn.net_self_heal(nets_with_v4(True), NOW + timedelta(minutes=1), cfg=CFG,
                       runner=r2, path=st_p2)
check("t10 an outage shorter than the threshold recovers without being 'healed'",
      st3["healed"] == 0 and st3["down_last_s"] == 60 and not r2.calls, json.dumps(st3))

# ------------------------------------------------------------ t11/t12 state
st_p3 = os.path.join(td, "iface.json")
with open(st_p3, "w", encoding="utf-8") as f:
    json.dump({"iface": "eth9", "down_runs": 40, "episode": 7, "episode_attempts": 5,
               "attempts": [{"at": "2026-01-01 00:00:00 UTC", "at_epoch": 1767225600,
                             "step": 1, "label": "old", "rcs": [0], "ok": True}]}, f)
st4 = mn.net_self_heal(nets_with_v4(False), NOW, cfg=CFG, runner=Runner(), path=st_p3)
check("t11 stale state for a different interface starts fresh",
      st4["iface"] == "wlan0" and st4["episode"] == 1 and st4["down_runs"] == 1
      and st4["attempts"] == [], json.dumps(st4))
st_p4 = os.path.join(td, "broken.json")
with open(st_p4, "w", encoding="utf-8") as f:
    f.write('{"devices": ')          # truncated write from a crash
st5 = mn.net_self_heal(nets_with_v4(False), NOW, cfg=CFG, runner=Runner(), path=st_p4)
check("t12 corrupt state file tolerated, counting restarts",
      st5["down_runs"] == 1 and st5["episode"] == 1, json.dumps(st5))
st_p5 = os.path.join(td, "missing.json")
st6 = mn.net_self_heal(nets_with_v4(False), NOW, cfg=CFG, runner=Runner(), path=st_p5)
check("t12 missing state file tolerated", st6["down_runs"] == 1, json.dumps(st6))
check("t16 state written atomically (no .tmp left, valid JSON on disk)",
      not os.path.exists(st_p5 + ".tmp")
      and json.load(open(st_p5, encoding="utf-8"))["down_runs"] == 1)

# ------------------------------------------------------------- t13/t14 guards
r3 = Runner()
st7 = mn.net_self_heal({}, NOW, cfg=CFG, runner=r3, path=st_p5)
check("t13 iproute2 unreadable: no counting, no repair, state untouched",
      st7["down_runs"] == 1 and not r3.calls, json.dumps(st7))
st8 = mn.net_self_heal(nets_with_v4(False), NOW + timedelta(minutes=1), cfg=CFG,
                       runner=r3, path=st_p5)
check("t13 the next valid snapshot continues where it stopped",
      st8["down_runs"] == 2 and not r3.calls, json.dumps(st8))
st_p6 = os.path.join(td, "off.json")
check("t14 iface \"\" -> None and no state file written",
      mn.net_self_heal(nets_with_v4(False), NOW, cfg={"iface": ""}, runner=Runner(),
                       path=st_p6) is None and not os.path.exists(st_p6))

# --------------------------------------------------------- t15 attempt window
st_p7 = os.path.join(td, "keep.json")
many = {"iface": "wlan0", "down_runs": 3, "down_since": "x", "down_since_epoch": 1,
        "episode": 1, "episode_attempts": 9,
        "attempts": ([{"at": "2020-01-01 00:00:00 UTC", "at_epoch": 1577836800,
                       "step": 1, "label": "ancient", "rcs": [0], "ok": True}]
                     + [{"at": (NOW - timedelta(minutes=k)).strftime("%Y-%m-%d %H:%M:%S UTC"),
                         "at_epoch": int((NOW - timedelta(minutes=k)).timestamp()),
                         "step": 1, "label": "old", "rcs": [0], "ok": True}
                        for k in range(400, 20, -10)])}
with open(st_p7, "w", encoding="utf-8") as f:
    json.dump(many, f)
st9 = mn.net_self_heal(nets_with_v4(False), NOW, cfg=CFG, runner=Runner(), path=st_p7)
check("t15 attempts older than keep_min are dropped, newest 20 kept",
      len(st9["attempts"]) == 20 and all(a["label"] != "ancient" for a in st9["attempts"]),
      str(len(st9["attempts"])))

# -------------------------------------------------------- t17 page + t18 tag
down_state = {"iface": "wlan0", "down_runs": 12, "down_since": "2026-11-29 19:40:00 UTC",
              "down_since_epoch": int((NOW - timedelta(minutes=12)).timestamp()),
              "episode": 1, "episode_attempts": 1,
              "attempts": [{"at": "2026-11-30 20:55:00 UTC",
                            "at_epoch": int((NOW - timedelta(minutes=5)).timestamp()),
                            "episode": 1, "step": 1, "label": "link bounce",
                            "rcs": [0, 0, 1], "ok": False}]}
note = mn.render_net_heal_html(down_state, NOW, cfg=CFG)
check("t17 outage note: red, duration, since-when and the failed attempt",
      "color:#c33" in note and "no IPv4 since 2026-11-29 19:40:00 UTC" in note
      and "UTC (12 m 00 s)" in note and "UTC UTC" not in note
      and "self-heal #1 link bounce" in note and "rc 0/0/1" in note,
      note)
ok_state = dict(down_state, down_runs=0, down_since=None, down_since_epoch=None,
                recovered_at="2026-11-30 21:05:00 UTC", down_last_s=1500, healed=1)
note_ok = mn.render_net_heal_html(ok_state, NOW, cfg=CFG)
check("t17 after recovery: quiet grey note with the recovered time",
      "color:#c33" not in note_ok and "IPv4 loss for 25 m 00 s" in note_ok
      and "recovered 2026-11-30 21:05:00 UTC" in note_ok and "self-heal #1" in note_ok
      and "UTC UTC" not in note_ok, note_ok)
check("t17 healthy and never active -> no note at all",
      mn.render_net_heal_html({"iface": "wlan0", "down_runs": 0, "attempts": []}, NOW,
                              cfg=CFG) == ""
      and mn.render_net_heal_html(None, NOW, cfg=CFG) == "")
check("t18 ok-line tag while down shows the failing step",
      mn.net_heal_tag(down_state, NOW, cfg=CFG)
      == "net-heal wlan0 down 12 min FAILED link bounce rc=0/0/1",
      mn.net_heal_tag(down_state, NOW, cfg=CFG))
check("t18 ok-line tag after recovery still names the last (failed) attempt",
      mn.net_heal_tag(ok_state, NOW, cfg=CFG)
      == "net-heal wlan0 recovered 1500 s FAILED link bounce rc=0/0/1",
      mn.net_heal_tag(ok_state, NOW, cfg=CFG))
healed_state = dict(ok_state, attempts=[dict(ok_state["attempts"][0], rcs=[0, 0, 0],
                                             ok=True)])
check("t18 tag with a successful last attempt",
      mn.net_heal_tag(healed_state, NOW, cfg=CFG)
      == "net-heal wlan0 recovered 1500 s link bounce",
      mn.net_heal_tag(healed_state, NOW, cfg=CFG))
check("t18 nothing to report -> no tag",
      mn.net_heal_tag({"iface": "wlan0", "down_runs": 0, "attempts": []}, NOW, cfg=CFG)
      is None and mn.net_heal_tag(None, NOW, cfg=CFG) is None)

# --------------------------------------------------------------- t19 full page
out = os.path.join(td, "neighbors.html")
old_out, old_sysfile = mn.HTML_OUT, mn.read_sysfile
mn.HTML_OUT = out
mn.read_sysfile = lambda p: "90000 180000" if p == "/proc/uptime" else old_sysfile(p)
try:
    mn.write_html(rows=[("AABB0011", 20, -160)], now_utc=NOW, nodes_ever=None,
                  usb_infos=[{"port": "/dev/ttyUSB0", "role": "meshcore", "ok": True,
                              "product": "CP2102", "vid_pid": "10c4:ea60",
                              "usb_path": "1-1.2", "details": "-"}],
                  ntp={"tz": "Europe/Berlin (CET, +0100)", "ntp": "active", "synced": "yes"},
                  ups=None, wd_devices={}, storages=[], temps=[], temps_ever={},
                  nets=nets_with_v4(False), net_heal=down_state)
    page = open(out, encoding="utf-8").read()
finally:
    mn.HTML_OUT, mn.read_sysfile = old_out, old_sysfile
check("t19 note sits directly under the network table, section order unchanged",
      page.find('<h3>USB device watchdog</h3>') < page.find('<h3>Network interfaces</h3>')
      < page.find('id="tbl-net"') < page.find("no IPv4 since 2026-11-29")
      < page.find('<h3>Storage</h3>'),
      str((page.find('<h3>Network interfaces</h3>'), page.find("no IPv4 since"),
           page.find('<h3>Storage</h3>'))))
out2 = os.path.join(td, "plain.html")
mn.HTML_OUT = out2
try:
    mn.write_html(rows=[], now_utc=NOW, nodes_ever={}, nets=nets_with_v4(True))
    page2 = open(out2, encoding="utf-8").read()
finally:
    mn.HTML_OUT = old_out
check("t19 no net_heal argument (F26 page) still renders, note absent",
      'id="tbl-net"' in page2 and "self-heal" not in page2)

# ------------------------------------------------------------- t20 ladder safety
allowed = set(mn.NET_HEAL_ALLOWED)
bad = [(label, argv) for label, cmds in mn.NET_HEAL_LADDER for argv in cmds
       if not argv or argv[0] not in allowed]
check("t20 every ladder command uses an allowlisted binary",
      not bad and len(mn.NET_HEAL_LADDER) == 4, str(bad))
check("t20 ladder steps have unique labels; only the F37 reboot rung has no argv",
      len({label for label, _ in mn.NET_HEAL_LADDER}) == len(mn.NET_HEAL_LADDER)
      and [bool(cmds) for _, cmds in mn.NET_HEAL_LADDER] == [True, True, True, False]
      and mn.NET_HEAL_LADDER[3][0] == "reboot")
check("t20 systemctl stays off the command allowlist (it would open poweroff/halt)",
      "systemctl" not in allowed and "shutdown" not in allowed
      and "poweroff" not in allowed, str(sorted(allowed)))

print(f"\nF36: {len(PASS)} checks passed")
shutil.rmtree(td, ignore_errors=True)
