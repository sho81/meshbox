#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""F44 regression suite — bootable mirror of the box onto the second USB stick.

Plan: DK0MAV-Vollspiegel-Backup-Plan-F44.md, Baustein A. The mirror is the only
artifact in this repository that writes to a disk in a running box, so the suite
does not test a model of the script: it sources the real script and calls its real
functions, then runs its real rewrite code against temp trees.

  t1   artifacts exist: script, service, timer
  t2   SPDX header on every new file
  t3   gate: the live root on the target disk is refused (mirroring onto itself)
  t4   gate: target and source sharing a filesystem UUID is refused
  t5   gate: target and source sharing a FAT volume ID is refused
  t6   gate: a target partition of the wrong filesystem type is refused
  t7   gate: a target smaller than source+headroom is refused
  t8   gate: rescue lock (F39 boot storm) is refused
  t9   gate: fresh boot / ongoing reboot (uptime) is refused
  t10  gate: an already mounted target is refused
  t11  gate: the known-good box state passes every gate
  t12  PARTUUID sanity: only the msdos <8 hex>-<n> form may enter boot files
  t13  fixup: cmdline.txt root= token is retargeted, everything else untouched
  t14  fixup: both PARTUUID lines of fstab are retargeted by their fs type
  t15  fixup: a UUID-based fstab line (the USB log stick) stays untouched
  t16  fixup: idempotent — a second run leaves the same bytes
  t17  fixup: a cmdline it does not understand is refused, not guessed
  t18  fixup: a PARTUUID line with an unknown fs type is refused
  t19  fixup: unusable target PARTUUIDs are refused
  t20  verify: a complete boot chain passes
  t21  verify: a missing kernel / wrong cmdline / wrong fstab fails
  t22  two rsync passes per filesystem, and the record dir is excluded
  t23  fsck runs read-only (-n) on unmounted partitions
  t24  manifest: valid JSON, schema keys, ok flag, fsck return codes
  t25  manifest: names the target PARTUUIDs and the source engine hash
  t26  a lock guards the run (no two mirrors at once)
  t27  the script never addresses a whole disk for writing, never mounts by UUID
  t28  no shutdown/poweroff/halt anywhere (F37 policy applies to the mirror too)
  t29  the timer slot is after the F37 window (Sun, late enough for its tolerance)
  t30  the service is one-shot, bounded, and skips during a rescue storm
  t31  the mirror gets no fstab entry (a sick target must not hang the box's boot)
  t32  --selftest lists the override surface this suite depends on
  t33  an unknown flag is a usage error (rc 2), and sourcing does nothing
  t34  CI runs this suite
  t35  no site addressing in the new artifacts (public repo, F41 t24 rule)
  t36  --init may enter the cloned-ID state that --sync refuses, but never the
       'live root is on the target disk' state
  t37  the mirror carries its own reconstruction record (README, block layout, IDs)
  t38  --verify/--fixup mount the unmounted stick themselves, and clean up again
  t39  --check reports the age of the last run (a stale mirror is the real risk)
  t40  every manifest value read from the environment is exported (no silent null)
  t41  --layout gates: only a virgin, unmounted, big-enough stick that is not the
       running system's own disk may be repartitioned
  t42  --layout needs --yes and writes exactly the two-partition geometry
       (p1 fat32 + lba flag, p2 to the end) to $DST_DISK and nothing else
  t43  the partition-table rewrite stays inside do_layout: no sfdisk/fdisk, and
       parted never sees a partition device
  t44  a stick without the two-partition shape is refused with the --layout hint
  t45  the udev rule and the target-disk drop-in stay in step with the script
       (same labels, one device letter, no partition work in a helper file)
  t46  the box config may name the target devices (hand-typed --verify must find the
       stick), with env still winning and the gates still deciding
"""

import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import time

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


ROOT = os.path.dirname(HERE)
DEPLOY = os.path.join(ROOT, "deploy")
if not os.path.isdir(DEPLOY):
    DEPLOY = os.path.dirname(_find(os.path.join("deploy", "meshbox-mirror.sh")))

SCRIPT = os.path.join(DEPLOY, "meshbox-mirror.sh")
SERVICE = os.path.join(DEPLOY, "meshbox-mirror.service")
TIMER = os.path.join(DEPLOY, "meshbox-mirror.timer")
FSTAB = os.path.join(DEPLOY, "etc-fstab")
check("t1 the three F44 artifacts exist",
      all(os.path.isfile(p) for p in (SCRIPT, SERVICE, TIMER)),
      str([SCRIPT, SERVICE, TIMER]))


def text_of(path):
    if not os.path.isfile(path):
        return ""
    with open(path, encoding="utf-8") as f:
        return f.read()


SCRIPT_TXT = text_of(SCRIPT)
SERVICE_TXT = text_of(SERVICE)
TIMER_TXT = text_of(TIMER)

def head_lines(text, n=5):
    return "\n".join(text.splitlines()[:n])


check("t2 the script carries the SPDX header, the unit files name their feature",
      "SPDX-License-Identifier: MIT" in SCRIPT_TXT
      and "F44" in head_lines(SERVICE_TXT) and "F44" in head_lines(TIMER_TXT),
      SCRIPT_TXT[:80])


def code_only(text):
    """Full-line comments dropped: comments are exactly where the script explains
    what it deliberately does NOT do (e.g. 'no dd of=/dev/...')."""
    return "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("#"))


SCRIPT_CODE = code_only(SCRIPT_TXT)

# ---------------------------------------------------------- sourcing the real script
# The script returns early when it is sourced, so the gate function below is the one
# that runs on the box, not a copy of it.
def bash(src, env_extra=None):
    env = dict(os.environ)
    env.update(env_extra or {})
    return subprocess.run(["bash", "-c", src], capture_output=True, text=True, env=env)


r = bash(f'set -u; source "{SCRIPT}"; type -t evaluate_gates; type -t fixup; '
         f'type -t do_sync; echo "MODE=$MODE"')
check("t33 sourcing the script defines the functions and performs no action",
      r.stdout.split() == ["function", "function", "function", "MODE=sync"],
      r.stdout + r.stderr)


def gates(*args):
    """Call the real gate function with the real argument order."""
    arglist = " ".join('"%s"' % a for a in args)
    r = bash(f'set -u; source "{SCRIPT}"; SRC_ROOT_DEV=/dev/mmcblk0p2 '
             f'SRC_BOOT_DEV=/dev/mmcblk0p1 DST_ROOT_DEV=/dev/sdb2 DST_BOOT_DEV=/dev/sdb1 '
             f'DST_DISK=/dev/sdb; evaluate_gates {arglist}')
    return r.returncode, (r.stdout + r.stderr).strip()


GOOD = ["/dev/mmcblk0p2", "sdb", "mmcblk0", "14955315200", "5741481984",
        "deadbeef-1111-2222-3333-444444444444", "11111111-aaaa-bbbb-cccc-dddddddddddd",
        "F587071F", "11223344", "vfat", "ext4", "no", "3600", ""]
rc, out = gates(*GOOD)
check("t11 the known-good box state passes every gate", rc == 0, out)

same = list(GOOD)
same[2] = "sdb"                                    # live root's disk == target disk
rc, out = gates(*same)
check("t3 the live root on the target disk is refused",
      rc != 0 and "refusing to mirror onto itself" in out, out)

same = list(GOOD)
same[6] = same[5]                                  # target ext4 UUID == source
rc, out = gates(*same)
check("t4 a target sharing the source's filesystem UUID is refused",
      rc != 0 and "share the UUID" in out, out)

same = list(GOOD)
same[6] = ""                                       # no UUID at all (foreign filesystem)
rc, out = gates(*same)
check("t4 an unrecognised target filesystem is refused as well",
      rc != 0 and "share the UUID" in out, out)

same = list(GOOD)
same[8] = same[7]                                  # target FAT serial == source
rc, out = gates(*same)
check("t5 a target sharing the source's boot volume ID is refused",
      rc != 0 and "share the boot volume ID" in out, out)

same = list(GOOD)
same[10] = "ext4"                                  # p2 is not ext4
same[9] = "ext4"                                   # p1 is not vfat either
rc, out = gates(*same)
check("t6 a target partition of the wrong filesystem type is refused",
      rc != 0 and "not vfat" in out, out)

same = list(GOOD)
same[3] = "6000000000"                             # 6 GB target, 5.7 GB used + 1 GB headroom
rc, out = gates(*same)
check("t7 a target too small for source+headroom is refused",
      rc != 0 and "cannot hold" in out, out)

same = list(GOOD)
same[11] = "yes"                                   # rescue.lock present
rc, out = gates(*same)
check("t8 a rescue lock (F39 boot storm) stops the mirror",
      rc != 0 and "rescue lock" in out, out)

same = list(GOOD)
same[12] = "30"                                    # box just booted / is rebooting
rc, out = gates(*same)
check("t9 a box that just booted or is rebooting is left alone",
      rc != 0 and "uptime" in out, out)

same = list(GOOD)
same[13] = "/mnt/mirror-root"                      # stale mount from an interrupted run
rc, out = gates(*same)
check("t10 an already mounted target is refused (no writing through a foreign mount)",
      rc != 0 and "unmount it first" in out, out)

# ------------------------------------------------------------------ PARTUUID sanity
r = bash(f'set -u; source "{SCRIPT}"; '
         f'for v in 12ab34cd-02 9a8b7c6d-1 12AB34CD-12 "12ab34cd-0" "g2ab34cd-02" '
         f'"12ab34cd-02-x" "" "9a8b7c6d-02-extended"; do puuid_ok "$v" && echo "OK $v"; done')
ok = r.stdout.split()
check("t12 only the msdos PARTUUID form may enter boot files",
      ok == ["OK", "12ab34cd-02", "OK", "9a8b7c6d-1", "OK", "12AB34CD-12",
             "OK", "12ab34cd-0"], r.stdout + r.stderr)

# --------------------------------------------------------------- init vs sync gates
# The mirror that exists on this box today was cloned with a card reader and carries
# the source's UUID and FAT serial. --sync must refuse exactly that state, and --init
# must be able to enter it, otherwise the tool cannot fix the problem it exists for.
COLLIDED = list(GOOD)
COLLIDED[6] = COLLIDED[5]
COLLIDED[8] = COLLIDED[7]
rc_sync, out_sync = gates(*COLLIDED)
r = bash(f'set -u; source "{SCRIPT}"; SRC_ROOT_DEV=/dev/mmcblk0p2 SRC_BOOT_DEV=/dev/mmcblk0p1 '
         f'DST_ROOT_DEV=/dev/sdb2 DST_BOOT_DEV=/dev/sdb1 DST_DISK=/dev/sdb; '
         f'evaluate_gates {" ".join(chr(34) + a + chr(34) for a in COLLIDED)} "init"')
check("t36 a cloned target sharing the source's IDs blocks --sync but not --init",
      rc_sync != 0 and r.returncode == 0, out_sync + " | " + r.stdout + r.stderr)

danger = list(COLLIDED)
danger[2] = "sdb"                                  # live root on the target disk
r = bash(f'set -u; source "{SCRIPT}"; SRC_ROOT_DEV=/dev/mmcblk0p2 SRC_BOOT_DEV=/dev/mmcblk0p1 '
         f'DST_ROOT_DEV=/dev/sdb2 DST_BOOT_DEV=/dev/sdb1 DST_DISK=/dev/sdb; '
         f'evaluate_gates {" ".join(chr(34) + a + chr(34) for a in danger)} "init"')
check("t36 --init relaxes only the identity gates — never the 'own root' gate",
      r.returncode != 0 and "refusing to mirror onto itself" in (r.stdout + r.stderr),
      r.stdout + r.stderr)

r = bash(f'set -u; source "{SCRIPT}"; DST_DISK=/dev/sdb DST_BOOT_DEV=/dev/sdb1 '
         f'DST_ROOT_DEV=/dev/sdb2; run_gates init; echo rc=$?')
check("t36 --init refuses a disk that is absent or has no two-partition layout",
      "rc=1" in r.stdout
      and ("two-partition layout" in (r.stdout + r.stderr)
           or "not a block device" in (r.stdout + r.stderr)),
      r.stdout + r.stderr)

# ---------------------------------------------------------------- fixup against trees
TD = tempfile.mkdtemp(prefix="f44-")
BOOT = os.path.join(TD, "boot")
ROOT_M = os.path.join(TD, "root")
os.makedirs(BOOT)
os.makedirs(os.path.join(ROOT_M, "etc"))
os.makedirs(os.path.join(ROOT_M, "usr", "local", "bin"))

SRC_CMDLINE = ("console=serial0,115200 console=tty1 root=PARTUUID=9a8b7c6d-02 "
               "rootfstype=ext4 fsck.repair=yes rootwait ds=nocloud;i=rpi-imager-1776003431980 "
               "cfg80211.ieee80211_regdom=DE\n")
SRC_FSTAB = (
    "proc\t\t\t/proc\t\t\tproc\tdefaults\t\t  0       0\n"
    "PARTUUID=9a8b7c6d-01  /boot/firmware  vfat    defaults          0       2\n"
    "PARTUUID=9a8b7c6d-02  /               ext4    defaults,noatime  0       1\n"
    "UUID=deadbeef-1234-5678-9abc  /var/log/piupsmonitor-logs  ext4  "
    "noatime,data=ordered,nofail  0 0\n"
    "tmpfs\t/tmp\ttmpfs\tnodev,nosuid,size=10M\t0 0\n")

with open(os.path.join(BOOT, "cmdline.txt"), "w") as f:
    f.write(SRC_CMDLINE)
with open(os.path.join(ROOT_M, "etc", "fstab"), "w") as f:
    f.write(SRC_FSTAB)
for name in ("bootcode.bin", "config.txt", "start.elf", "start_x.elf", "kernel8.img",
             "initramfs8", "bcm2710-rpi-3-b-plus.dtb"):
    open(os.path.join(BOOT, name), "w").close()
open(os.path.join(ROOT_M, "etc", "machine-id"), "w").close()
open(os.path.join(ROOT_M, "usr", "local", "bin", "mesh-neighbors.py"), "w").close()

ENV = {"MESHBOX_MIRROR_BOOT_MNT": BOOT, "MESHBOX_MIRROR_ROOT_MNT": ROOT_M,
       "MESHBOX_MIRROR_BOOT_PARTUUID": "12ab34cd-01",
       "MESHBOX_MIRROR_ROOT_PARTUUID": "12ab34cd-02"}


def run_mode(mode, env_extra=None):
    env = dict(ENV)
    env.update(env_extra or {})
    return bash(f'set -u; source "{SCRIPT}"; {mode}', env)


r = run_mode('MODE=fixup; collect_facts; fixup')
check("t13 fixup rewrites the root= token in cmdline.txt",
      r.returncode == 0
      and open(os.path.join(BOOT, "cmdline.txt")).read()
      == SRC_CMDLINE.replace("root=PARTUUID=9a8b7c6d-02", "root=PARTUUID=12ab34cd-02"),
      r.stdout + r.stderr)

cmd_after = open(os.path.join(BOOT, "cmdline.txt")).read()
check("t13 fixup leaves the rest of cmdline.txt byte-identical",
      cmd_after.replace("root=PARTUUID=12ab34cd-02", "X")
      == SRC_CMDLINE.replace("root=PARTUUID=9a8b7c6d-02", "X"), repr(cmd_after))

fstab_after = open(os.path.join(ROOT_M, "etc", "fstab")).read()
check("t14 fixup retargets the boot line to the target's -01 and the root line to -02",
      "PARTUUID=12ab34cd-01  /boot/firmware  vfat" in fstab_after
      and "PARTUUID=12ab34cd-02  /               ext4" in fstab_after,
      repr(fstab_after))
check("t14 fixup keeps the mount options and fs_passno of both lines",
      "PARTUUID=12ab34cd-02  /               ext4    defaults,noatime  0       1"
      in fstab_after, repr(fstab_after))
check("t15 fixup does not touch a UUID-based line (the USB log stick stays the stick)",
      "UUID=deadbeef-1234-5678-9abc  /var/log/piupsmonitor-logs" in fstab_after
      and "tmpfs" in fstab_after and "proc" in fstab_after, repr(fstab_after))

before = (hashlib.md5(open(os.path.join(BOOT, "cmdline.txt"), "rb").read()).hexdigest(),
          hashlib.md5(open(os.path.join(ROOT_M, "etc", "fstab"), "rb").read()).hexdigest())
r = run_mode('MODE=fixup; collect_facts; fixup')
after = (hashlib.md5(open(os.path.join(BOOT, "cmdline.txt"), "rb").read()).hexdigest(),
         hashlib.md5(open(os.path.join(ROOT_M, "etc", "fstab"), "rb").read()).hexdigest())
check("t16 fixup is idempotent — a weekly run rewrites the same bytes",
      r.returncode == 0 and before == after, f"{before} vs {after}")

bad_boot = os.path.join(TD, "badboot")
os.makedirs(bad_boot)
with open(os.path.join(bad_boot, "cmdline.txt"), "w") as f:
    f.write("console=tty1 root=/dev/mmcblk0p2 rootwait\n")
r = run_mode('MODE=fixup; collect_facts; fixup',
             {"MESHBOX_MIRROR_BOOT_MNT": bad_boot})
check("t17 a cmdline layout it does not understand is refused, not guessed",
      r.returncode != 0 and "no root=PARTUUID= token" in r.stderr, r.stdout + r.stderr)

bad_root = os.path.join(TD, "badroot")
os.makedirs(os.path.join(bad_root, "etc"))
with open(os.path.join(bad_root, "etc", "fstab"), "w") as f:
    f.write("PARTUUID=9a8b7c6d-01  /boot  btrfs  defaults  0 0\n"
            "PARTUUID=9a8b7c6d-02  /      ext4   defaults  0 1\n")
r = run_mode('MODE=fixup; collect_facts; fixup', {"MESHBOX_MIRROR_ROOT_MNT": bad_root})
check("t18 a PARTUUID line of an unexpected filesystem type is refused",
      r.returncode != 0 and "file system type" in r.stderr, r.stdout + r.stderr)

r = run_mode('MODE=fixup; collect_facts; fixup',
             {"MESHBOX_MIRROR_ROOT_PARTUUID": "/dev/mmcblk0p2"})
check("t19 an unusable target PARTUUID never reaches a boot file",
      r.returncode != 0 and "unusable" in (r.stdout + r.stderr), r.stdout + r.stderr)

# ---------------------------------------------------------------------- verify mode
r = run_mode('MODE=verify; collect_facts; verify_chain')
check("t20 a complete boot chain passes the proof", r.returncode == 0, r.stdout + r.stderr)

os.remove(os.path.join(BOOT, "kernel8.img"))
r = run_mode('MODE=verify; collect_facts; verify_chain')
check("t21 a missing kernel in the mirror is reported",
      r.returncode != 0 and "kernel8.img" in r.stderr, r.stdout + r.stderr)
open(os.path.join(BOOT, "kernel8.img"), "w").close()

with open(os.path.join(BOOT, "cmdline.txt"), "w") as f:
    f.write(SRC_CMDLINE)                     # source token again -> not bootable
r = run_mode('MODE=verify; collect_facts; verify_chain')
check("t21 a cmdline that still names the source root fails the proof",
      r.returncode != 0 and "does not name" in r.stderr, r.stdout + r.stderr)
run_mode('MODE=fixup; collect_facts; fixup')

with open(os.path.join(ROOT_M, "etc", "fstab"), "w") as f:
    f.write(SRC_FSTAB)                       # source PARTUUIDs again
r = run_mode('MODE=verify; collect_facts; verify_chain')
check("t21 an fstab that still mounts the source root fails the proof",
      r.returncode != 0 and "fstab" in r.stderr, r.stdout + r.stderr)

# ----------------------------------------------------------------- copy semantics
check("t22 four rsync passes: each filesystem is copied twice, the second pass is quiet",
      len(re.findall(r"\brsync_pass (boot|root)[12] ", SCRIPT_CODE)) == 4,
      str(re.findall(r"rsync_pass \S+", SCRIPT_CODE)))
check("t22 the package record inside the mirror is excluded, so it survives a re-run",
      SCRIPT_CODE.count('--exclude="/$RECORD_REL/"') == 2, "")
check("t22 lost+found is never copied between filesystems",
      SCRIPT_CODE.count("--exclude=/lost+found") == 4, "")
check("t22 a live source losing files mid-scan (rsync rc 24) is a warning, not a failure",
      "rc != 0 && rc != 24" in SCRIPT_CODE and "RSYNC_FAILED=1" in SCRIPT_CODE, "")

check("t23 fsck runs read-only: -n on both partitions, no write mode anywhere",
      '-f -n "$DST_ROOT_DEV"' in SCRIPT_CODE and 'FSCK_FAT" -n "$DST_BOOT_DEV"' in SCRIPT_CODE
      and not re.search(r"e2fsck[^\n]*(-y|-a|-p)\b", SCRIPT_CODE), "")

STATE = os.path.join(TD, "mirror-latest.json")
r = bash(f'set -u; source "{SCRIPT}"; STATE="{STATE}"; '
         f'export DST_DISK=/dev/sdb DST_BOOT_DEV=/dev/sdb1 DST_ROOT_DEV=/dev/sdb2 '
         f'DST_BOOT_PUUID=12ab34cd-01 DST_ROOT_PUUID=12ab34cd-02 '
         f'DST_ROOT_UUID=11111111-aaaa-bbbb-cccc-dddddddddddd DST_ROOT_SIZE=14955315200 '
         f'SRC_USED=5741481984 SRC_ROOT_UUID=deadbeef-1111-2222-3333-444444444444 '
         f'ENGINE="{os.path.join(ROOT_M, "usr", "local", "bin", "mesh-neighbors.py")}" '
         f'BOX_CONFIG=/nonexistent RECORD_REL=var/backups/meshbox-mirror '
         f'FSCK_ROOT_RC=0 FSCK_BOOT_RC=0 FSCK_OK=1 MIRROR_DURATIONS=\'{{"root1":312}}\' '
         f'RSYNC_RCS=" boot1=0 root1=0 boot2=0 root2=24" RSYNC_FAILED=0 '
         f'PKG_COUNT=611; write_manifest 1 "test run"')
doc = {}
try:
    doc = json.load(open(STATE, encoding="utf-8"))
except Exception as exc:                                    # noqa: BLE001
    check("t24 the manifest is valid JSON", False, f"{exc} :: {r.stdout}{r.stderr}")
check("t24 the manifest is valid JSON with the agreed schema keys",
      set(doc) >= {"schema", "epoch", "utc", "ok", "durations_s", "target", "fsck",
                   "rsync", "source", "record_dir"}, json.dumps(sorted(doc)))
check("t24 the manifest keeps the per-pass rsync return codes, so rc 24 stays visible",
      doc.get("rsync", {}).get("passes") == ["boot1=0", "root1=0", "boot2=0", "root2=24"]
      and doc["rsync"]["ok"] is True, json.dumps(doc.get("rsync")))
check("t24 the manifest carries the fsck verdict, which is the proof of a closed filesystem",
      doc.get("fsck", {}).get("ok") is True and doc.get("ok") is True
      and doc["fsck"]["root_rc"] == 0, json.dumps(doc.get("fsck")))
check("t25 the manifest names the target PARTUUIDs it made bootable",
      doc.get("target", {}).get("root_partuuid") == "12ab34cd-02"
      and doc["target"]["boot_partuuid"] == "12ab34cd-01", json.dumps(doc.get("target")))
check("t25 the manifest identifies what was copied (engine hash, package count, kernel)",
      doc.get("source", {}).get("packages_installed") == 611
      and doc["source"].get("engine_md5") is not None
      and doc["source"].get("kernel") == os.uname().release, json.dumps(doc.get("source")))
check("t25 the manifest records the durations, so '4-8 minutes' stays an assumption, not a claim",
      doc.get("durations_s", {}).get("root1") == 312, json.dumps(doc.get("durations_s")))

check("t26 a lock file guards the run (a timer plus a hand run must not overlap)",
      "flock -n 9" in SCRIPT_CODE and "/var/lock/meshbox-mirror.lock" in SCRIPT_CODE, "")

# ------------------------------------------------------------- what the script must not do
check("t27 no write to a whole disk device (dd/mkfs/wipefs only ever see partitions)",
      "of=/dev/" not in SCRIPT_CODE
      and not re.search(r"(mkfs|wipefs|e2fsck|fsck\.fat)[^\n]*\"\$DST_DISK\"", SCRIPT_CODE),
      "")
check("t27 nothing is ever mounted by UUID or by-uuid path (that is how the two media collide)",
      "by-uuid" not in SCRIPT_CODE and not re.search(r"mount\s+-U\b", SCRIPT_CODE)
      and 'mount "$DST' in SCRIPT_CODE, "")
check("t27 no partition-table rewrite in the sync path (the PARTUUIDs must stay stable)",
      "sfdisk" not in SCRIPT_CODE and "fdisk" not in SCRIPT_CODE
      and "mklabel" not in SCRIPT_CODE.split("do_layout()")[0], "")

FORBIDDEN = ("poweroff", "halt", "shutdown")
offenders = []
for label, txt in (("meshbox-mirror.sh", SCRIPT_CODE),
                   ("meshbox-mirror.service", code_only(SERVICE_TXT)),
                   ("meshbox-mirror.timer", code_only(TIMER_TXT))):
    for n, line in enumerate(txt.splitlines(), 1):
        for w in FORBIDDEN:
            if re.search(r"\b%s\b" % w, line):
                offenders.append(f"{label}:{n}: {w}")
check("t28 the mirror obeys the F37 never-shutdown rule too",
      not offenders, " | ".join(offenders))

# ------------------------------------------------------------------- unit artefacts
cal = re.findall(r"OnCalendar=(.+)", TIMER_TXT)
check("t29 the timer runs on a Sunday, like the F37 window it must not collide with",
      len(cal) == 1 and cal[0].strip().startswith("Sun *-*-*"), json.dumps(cal))
m = re.search(r"Sun \*-\*-\* (\d\d):(\d\d)", cal[0] if cal else "")
check("t29 the mirror slot is late enough to clear the F37 window plus its 90 min tolerance",
      m is not None and int(m.group(1)) * 60 + int(m.group(2)) >= 5 * 60,
      json.dumps(cal))
check("t29 the run is spread over the morning instead of a fixed minute",
      "RandomizedDelaySec=" in TIMER_TXT, "")
check("t29 a missed slot is caught up (the box may have been rebooting)",
      "Persistent=true" in TIMER_TXT, "")
check("t30 the service is one-shot and bounded, not a looping worker",
      "Type=oneshot" in SERVICE_TXT and "TimeoutStartSec=" in SERVICE_TXT, "")
check("t30 the mirror stands aside while a boot storm has the box in rescue",
      "ConditionPathExists=!/var/lib/meshcore/rescue.lock" in SERVICE_TXT, "")
check("t30 the service runs the installed script, not a copy in the repo",
      re.search(r"ExecStart=/usr/local/bin/meshbox-mirror\.sh --sync", SERVICE_TXT) is not None,
      SERVICE_TXT)
check("t30 the run is de-prioritised so the serial probe keeps its minute of radio",
      "Nice=" in SERVICE_TXT and "IOSchedulingClass=" in SERVICE_TXT, "")

fstab_txt = text_of(FSTAB)
check("t31 the mirror gets no fstab entry — a sick target may not hang the box's own boot",
      fstab_txt and not re.search(r"/dev/sdb2|\s/mnt/mirror", fstab_txt),
      fstab_txt[:200])

# ----------------------------------------------------------------------- mode dispatch
r = bash(f'bash "{SCRIPT}" --nonsense; echo rc=$?')
check("t33 an unknown flag is a usage error, not a silent default",
      "rc=2" in r.stdout and "usage" in (r.stdout + r.stderr), r.stdout + r.stderr)

r = bash(f'bash "{SCRIPT}" --selftest; echo rc=$?')
check("t32 --selftest lists the override surface this suite drives",
      "rc=0" in r.stdout
      and all(k in r.stdout for k in ("MESHBOX_MIRROR_DST_ROOT", "MESHBOX_MIRROR_STATE",
                                      "MESHBOX_MIRROR_HEADROOM_MB",
                                      "MESHBOX_MIRROR_BOOT_PARTUUID")),
      r.stdout[:400])

wf = text_of(os.path.join(ROOT, ".github", "workflows", "test.yml"))
check("t34 CI runs this suite", "test-f44.py" in wf, "")

# ------------------------------------------------------------------- privacy (public repo)
suspect = re.compile(r"\b(192\.168\.|10\.\d|172\.(1[6-9]|2\d|3[01])\.|44\.\d+\.\d+\.\d+)\b")
new_files = [SCRIPT, SERVICE, TIMER, os.path.join(HERE, "test-f44.py"),
             os.path.join(ROOT, "deploy", "udev-99-meshbox-mirror.rules"),
             os.path.join(ROOT, "deploy", "systemd-meshbox-mirror-10-target-disk.conf")]
bad = []
for p in new_files:
    for n, line in enumerate(text_of(p).splitlines(), 1):
        for hit in suspect.findall(line):
            bad.append(f"{os.path.basename(p)}:{n}: {hit}")
        for mac in re.findall(r"\b(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}\b", line):
            if not mac.lower().startswith("02:"):
                bad.append(f"{os.path.basename(p)}:{n}: MAC {mac}")
        for host in re.findall(r"\braspi[-\w]*\b", line):
            bad.append(f"{os.path.basename(p)}:{n}: hostname {host}")
check("t35 no site addressing in the F44 artifacts (the repo is public)",
      not bad, " | ".join(bad[:6]))

# ------------------------------------------------------- the record inside the mirror
r = bash(f'set -u; source "{SCRIPT}"; '
         f'MNT_ROOT="{ROOT_M}"; RECORD_REL=var/backups/meshbox-mirror; '
         f'ENGINE="{os.path.join(ROOT_M, "usr", "local", "bin", "mesh-neighbors.py")}"; '
         f'BOX_CONFIG=/nonexistent SRC_ROOT_DEV=/dev/mmcblk0p2 SRC_BOOT_DEV=/dev/mmcblk0p1 '
         f'DST_ROOT_DEV=/dev/sdb2 DST_BOOT_DEV=/dev/sdb1; '
         f'SRC_BOOT_MNT="{BOOT}"; collect_facts; write_record')
rec = os.path.join(ROOT_M, "var", "backups", "meshbox-mirror")
have = sorted(os.listdir(rec)) if os.path.isdir(rec) else []
check("t37 the mirror carries its own reconstruction record",
      r.returncode == 0 and {"README-current.txt", "blocklayout.txt", "blkid.txt"} <= set(have),
      f"{r.stdout}{r.stderr} files={have}")
readme = text_of(os.path.join(rec, "README-current.txt"))
check("t37 the record names what was copied: engine hash, package count, kernel",
      "engine md5:" in readme and "kernel running:" in readme
      and "dpkg packages installed:" in readme, readme[:200])
check("t37 the record captures the block layout and the filesystem IDs of both media",
      "PARTUUID" in text_of(os.path.join(rec, "blocklayout.txt"))
      and os.path.isfile(os.path.join(rec, "blkid.txt")),
      text_of(os.path.join(rec, "blocklayout.txt"))[:200])

# ------------------------------------------ verify/fixup on a stick that is unmounted
# Found on the box the morning after the first sync: the unit had finished and
# unmounted the stick, and the command the operator reaches for next -- `--verify` --
# answered 'target is not mounted' and failed. The stick's normal state IS unmounted,
# so --verify and --fixup now mount it themselves and clean up afterwards. Stub mount
# and umount on PATH: the whole script runs for real, only the mount syscall is faked.
run_mode('MODE=fixup; collect_facts; fixup')      # tree back to one consistent state

STUB = os.path.join(TD, "bin")
os.makedirs(STUB, exist_ok=True)
MOUNT_LOG = os.path.join(TD, "mount.log")
for name in ("mount", "umount"):
    p = os.path.join(STUB, name)
    with open(p, "w") as f:
        f.write('#!/bin/sh\nprintf "%s %%s %%s\\n" "$@" >> "%s"\nexit 0\n'
                % (name, MOUNT_LOG))
    os.chmod(p, 0o755)
STUB_ENV = {"PATH": STUB + os.pathsep + os.environ["PATH"]}
STUB_ENV.update({"MESHBOX_MIRROR_DST_BOOT": "/dev/fake1", "MESHBOX_MIRROR_DST_ROOT": "/dev/fake2"})
STUB_ENV.update(ENV)


def run_script(*args):
    env = dict(os.environ)
    env.update(STUB_ENV)
    return subprocess.run(["bash", SCRIPT] + list(args), capture_output=True,
                          text=True, env=env)


open(MOUNT_LOG, "w").close()
r = run_script("--verify")
mlog = text_of(MOUNT_LOG)
check("t38 --verify works on the stick's normal, unmounted state",
      r.returncode == 0 and "boot chain present" in (r.stdout + r.stderr),
      r.stdout + r.stderr)
check("t38 --verify mounts both partitions itself and unmounts them afterwards",
      mlog.count("mount /dev/fake") == 2 and mlog.count("umount ") == 2, repr(mlog))

os.remove(os.path.join(BOOT, "kernel8.img"))
r = run_script("--verify")
check("t38 --verify still fails loudly when the copied boot chain is incomplete",
      r.returncode != 0 and "verify: missing: boot/kernel8.img" in r.stderr,
      r.stdout + r.stderr)
open(os.path.join(BOOT, "kernel8.img"), "w").close()

STATE_AGE = os.path.join(TD, "age.json")
STUB_ENV["MESHBOX_MIRROR_STATE"] = STATE_AGE
with open(STATE_AGE, "w") as f:
    json.dump({"schema": 1, "epoch": int(time.time()) - 9 * 86400, "ok": True,
               "utc": "2026-11-27T05:30:00Z"}, f)
# --check runs the real gates, and a CI box has neither /dev/mmcblk0p2 nor /dev/sdb —
# so what this test asserts is the report, not the return code.
r = run_script("--check")
check("t39 --check reports how old the last mirror is, not only whether the gates pass",
      "last run: 9." in (r.stdout + r.stderr) and "ok=True" in (r.stdout + r.stderr),
      r.stdout[-500:] + r.stderr[-300:])

never_env = dict(STUB_ENV)
never_env["MESHBOX_MIRROR_STATE"] = os.path.join(TD, "none.json")
r = bash(f'bash "{SCRIPT}" --check', never_env)
check("t39 a box that has never been mirrored says so instead of pretending",
      "never been mirrored" in (r.stdout + r.stderr),
      r.stdout[-400:] + r.stderr[-300:])

# t40: every value the manifest reads from the environment must be exported. Found via
# F47: the dashboard's "Copied" row stayed empty because PKG_COUNT was set but not
# exported, so the manifest recorded packages_installed: null on every real run.
joined = re.sub(r"\\\s*\n", " ", SCRIPT_CODE)      # join shell line continuations
exports = " ".join(re.findall(r"^\s*export\s+(\S[\S ]*)$", joined, re.M))
manifest_env = set(re.findall(r'env\.get\("([A-Z_]+)"', SCRIPT_CODE))
unexported = sorted(v for v in manifest_env if v not in exports.split())
check("t40 every manifest value the script reads from env is actually exported",
      not unexported and {"MIRROR_DURATIONS", "PKG_COUNT"} <= manifest_env,
      f"unexported={unexported} env_reads={sorted(manifest_env)}")

# ------------------------------------------------------------------ --layout gates
# A virgin stick arrives with one big FAT partition (measured 2026-12-06: a 58.6 GB
# stick, single msdos partition, auto-mounted by the desktop). --sync cannot use that:
# the boot contract needs p1 FAT + p2 Ext4, and PARTUUID is <signature>-<number>, so
# p1 must be partition number 1. --layout creates the shape, and it is the only mode
# allowed to touch a whole disk.
def layout_gates(*args, env_extra=None):
    arglist = " ".join('"%s"' % a for a in args)
    r = bash(f'set -u; source "{SCRIPT}"; SRC_ROOT_DEV=/dev/mmcblk0p2 '
             f'SRC_BOOT_DEV=/dev/mmcblk0p1 DST_DISK=/dev/sda DST_BOOT_DEV=/dev/sda1 '
             f'DST_ROOT_DEV=/dev/sda2; evaluate_layout_gates {arglist}', env_extra)
    return r.returncode, (r.stdout + r.stderr).strip()


GOOD_LAYOUT = ["mmcblk0", "sda", "60035674112", "14536962048", "no", "3600", "", "no"]
rc, out = layout_gates(*GOOD_LAYOUT)
check("t41 a virgin stick, unmounted and big enough, passes the layout gates",
      rc == 0, out)

bad = list(GOOD_LAYOUT)
bad[0] = "sda"                                     # the box's own root disk
rc, out = layout_gates(*bad)
check("t41 the disk carrying the live root is never a layout target",
      rc != 0 and "not a mirror target" in out, out)

bad = list(GOOD_LAYOUT)
bad[7] = "yes"                                     # shape already there
rc, out = layout_gates(*bad)
check("t41 a stick that already has the shape is sent to --init, not repartitioned",
      rc != 0 and "--init" in out, out)

bad = list(GOOD_LAYOUT)
bad[6] = "/dev/sda1:/media/BIOS"                   # desktop auto-mount
rc, out = layout_gates(*bad)
check("t41 an automounted stick is refused — the mirror mounts the target itself",
      rc != 0 and "unmount it first" in out, out)

bad = list(GOOD_LAYOUT)
bad[2] = "16000000000"                             # used + headroom + boot p1 > disk
rc, out = layout_gates(*bad)
check("t41 a stick too small for source + headroom + boot partition is refused",
      rc != 0 and "cannot hold" in out, out)

bad = list(GOOD_LAYOUT)
bad[4] = "yes"                                     # F39 rescue storm
rc, out = layout_gates(*bad)
check("t41 no layout work while a boot storm has the box in rescue",
      rc != 0 and "rescue lock" in out, out)

bad = list(GOOD_LAYOUT)
bad[5] = "120"                                     # box has not settled
rc, out = layout_gates(*bad)
check("t41 layout waits for the box to settle, like every other mode",
      rc != 0 and "has not settled" in out, out)

rc, out = layout_gates(*GOOD_LAYOUT[:2], "17000000000", *GOOD_LAYOUT[3:])
check("t41 the geometry is overridable and the size gate follows the override",
      rc == 0 and layout_gates(*GOOD_LAYOUT[:2], "17000000000", *GOOD_LAYOUT[3:],
                               env_extra={"MESHBOX_MIRROR_P1_SIZE_MIB": "2048"})[1].count("cannot hold") == 1,
      out)

# ------------------------------------------------- --layout actually writes that shape
FAKE = os.path.join(TD, "fake-parted")
LOG = os.path.join(TD, "parted-args")
with open(FAKE, "w") as f:
    f.write('#!/bin/sh\n')
    f.write('printf "%s\\n" "$*" >> "' + LOG + '"\n')
os.chmod(FAKE, 0o755)

r = bash(f'set -u; source "{SCRIPT}"; DST_DISK=/dev/sda MODE=layout YES=0; do_layout; echo rc=$?')
check("t42 --layout without --yes is a refusal (rc 2), nothing is written",
      r.returncode == 0 and "rc=2" in r.stdout and "add --yes" in (r.stdout + r.stderr)
      and not os.path.exists(LOG),
      r.stdout + r.stderr)

r = bash(f'set -u; source "{SCRIPT}"; DST_DISK=/dev/sda MODE=layout YES=1 PARTED="{FAKE}"; '
         f'do_layout; echo rc=$?')
args_txt = text_of(LOG)
lines = [ln for ln in args_txt.splitlines() if ln.strip()]
check("t42 --layout --yes calls parted once, on $DST_DISK, with -- before the sub-commands",
      r.returncode == 0 and "rc=0" in r.stdout and len(lines) == 1
      and lines[0].startswith("-s /dev/sda -- "),
      r.stdout + r.stderr + " | " + args_txt)
joined = lines[0] if lines else ""
check("t42 the geometry is the boot contract: msdos, p1 fat32 with the lba flag, p2 to the end",
      "mklabel msdos" in joined and "mkpart primary fat32 8MiB 520MiB" in joined
      and "set 1 lba on" in joined and "mkpart primary 520MiB 100%" in joined,
      joined)

r = bash(f'set -u; source "{SCRIPT}"; P1_START_MIB=16 P1_SIZE_MIB=1024 DST_DISK=/dev/sda '
         f'MODE=layout YES=1 PARTED="{FAKE}"; do_layout')
joined2 = (text_of(LOG).splitlines() or [""])[-1]
check("t42 the geometry comes from the overrides, not from a hard-coded string",
      "mkpart primary fat32 16MiB 1040MiB" in joined2
      and "mkpart primary 1040MiB 100%" in joined2, joined2)

# ------------------------------------------------------- where the rewrite may happen
m = re.search(r"do_layout\(\) \{(.*?)\n\}", SCRIPT_CODE, re.S)
body = m.group(1) if m else ""
check("t43 the whole-disk write lives in do_layout only, behind the --yes check",
      body and "mklabel" in body and body.index('--yes') < body.index("PARTED"),
      body[:120])
check("t43 parted never sees a partition device (only $DST_DISK)",
      not re.search(r'"\$DST_(BOOT|ROOT)_DEV"', body)
      and not re.search(r"(parted|mklabel)[^\n]*/dev/[a-z]+[0-9]", SCRIPT_CODE), "")
check("t43 the layout mode is wired into the CLI and its gates",
      "--layout) MODE=layout" in SCRIPT_CODE
      and "layout) run_gates layout" in SCRIPT_CODE
      and "evaluate_layout_gates" in SCRIPT_CODE, "")

r = bash(f'set -u; source "{SCRIPT}"; DST_DISK=/dev/sdz DST_BOOT_DEV=/dev/sdz1 '
         f'DST_ROOT_DEV=/dev/sdz2 MODE=sync; run_gates sync; echo rc=$?')
out = (r.stdout + r.stderr)
hint = re.search(r'two-partition layout is missing[^\n]*', SCRIPT_CODE)
check("t44 a stick that is not there is refused, and a stick without the shape is told "
      "to use --layout (an operator on the box must be pointed at the way forward)",
      "rc=1" in out and "not a block device" in out
      and bool(hint) and "--layout" in hint.group(0) and "--yes" in hint.group(0),
      out[:300] + " | " + (hint.group(0) if hint else "no hint"))

# ------------------------------------------------- the two files that keep the stick free
# A mirror that cannot run because a desktop grabbed the stick is the failure mode this
# pair exists for; the pair only works while both files name the same labels/devices.
UDEV_RULE = text_of(os.path.join(ROOT, "deploy", "udev-99-meshbox-mirror.rules"))
DROPIN = text_of(os.path.join(ROOT, "deploy", "systemd-meshbox-mirror-10-target-disk.conf"))
labels = dict(re.findall(r'^(BOOT_LABEL|ROOT_LABEL)=\$\{[A-Z_]+:-(\S+)\}', SCRIPT_CODE, re.M))
rule_labels = set(re.findall(r'ENV\{ID_FS_LABEL\}=="([^"]+)"', UDEV_RULE))
check("t45 the udev rule hides exactly the labels --init writes (no silent label drift)",
      len(labels) == 2 and rule_labels == set(labels.values())
      and 'UDISKS_IGNORE}="1"' in UDEV_RULE,
      f"script={labels} rule={sorted(rule_labels)}")
disk_vars = dict(re.findall(r"Environment=(MESHBOX_MIRROR_DST_\w+)=(\S+)", DROPIN))
check("t45 the target-disk drop-in names disk, boot and root together, one letter",
      {"MESHBOX_MIRROR_DST_DISK", "MESHBOX_MIRROR_DST_BOOT", "MESHBOX_MIRROR_DST_ROOT"}
      <= set(disk_vars)
      and len({re.sub(r"\d+$", "", v) for v in disk_vars.values()}) == 1,
      str(disk_vars))
check("t45 the pair stays a helper: no partition table work and no automount of the root",
      "mklabel" not in DROPIN and "fstab" not in UDEV_RULE.split("Install:")[-1]
      and "/var/log" not in DROPIN, "")

# ------------------------------------------------- where the target devices come from
# Measured 2026-12-06: on a box whose stick is sda, a hand-typed `--verify` looked for
# /dev/sdb1 and failed, because the systemd drop-in's environment covers the timer but
# not the command an operator types. The box config may name the target; the gates still
# decide, so a wrong name in a config file cannot cause damage.
CFG = os.path.join(TD, "box-config.json")


def write_cfg(payload):
    with open(CFG, "w", encoding="utf-8") as f:
        f.write(payload)


def targets(env_extra=None):
    env = {"MESHBOX_MIRROR_BOX_CONFIG": CFG}
    env.update(env_extra or {})
    r = bash(f'set -u; source "{SCRIPT}"; echo "$DST_DISK|$DST_BOOT_DEV|$DST_ROOT_DEV"', env)
    return r.stdout.strip(), (r.stdout + r.stderr).strip()


write_cfg('{"mirror_dst_disk": "/dev/sda", "mirror_dst_boot": "/dev/sda1",'
          ' "mirror_dst_root": "/dev/sda2"}')
out, _ = targets()
check("t46 the box config may name the target devices (the emergency command needs them)",
      out == "/dev/sda|/dev/sda1|/dev/sda2", out)

write_cfg('{"mirror_dst_disk": "/dev/sdb"}')
out, _ = targets()
check("t46 a configured disk without partitions derives <disk>1 and <disk>2 (disk and "
      "partitions must never come from different places)",
      out == "/dev/sdb|/dev/sdb1|/dev/sdb2", out)

write_cfg('{"mirror_dst_disk": "/dev/sda", "mirror_dst_boot": "/dev/sda1",'
          ' "mirror_dst_root": "/dev/sda2"}')
out, _ = targets({"MESHBOX_MIRROR_DST_DISK": "/dev/sdz"})
check("t46 an explicit environment overrides the config completely (the units' layer wins)",
      out.split("|")[0] == "/dev/sdz" and "sda" not in out, out)

write_cfg('{"mirror_dst_disk": "auto", "mirror_dst_boot": 7}')
out, _ = targets()
check("t46 a config value that is not a /dev/ name is ignored, not guessed",
      out == "/dev/sdb|/dev/sdb1|/dev/sdb2", out)

write_cfg('{"mirror_dst_disk": "/dev/sda"')          # truncated JSON
out, _ = targets()
check("t46 an unreadable or broken box config does not break the script",
      out == "/dev/sdb|/dev/sdb1|/dev/sdb2", out)

write_cfg('{"mirror_dst_disk": "/dev/mmcblk0"}')
r = bash(f'set -u; source "{SCRIPT}"; SRC_ROOT_DEV=/dev/mmcblk0p2 '
         f'SRC_BOOT_DEV=/dev/mmcblk0p1; collect_facts; run_gates sync; echo rc=$?',
         {"MESHBOX_MIRROR_BOX_CONFIG": CFG})
check("t46 naming the live root's disk in a config file still cannot pass the gates",
      "rc=1" in r.stdout and "gates pass" not in (r.stdout + r.stderr)
      and (("onto itself" in (r.stdout + r.stderr))          # box with that disk present
           or "not a block device" in (r.stdout + r.stderr)  # test machine without it
           or "two-partition layout" in (r.stdout + r.stderr)),
      (r.stdout + r.stderr)[:300])

print(f"\nF44: {len(PASS)} checks passed")
