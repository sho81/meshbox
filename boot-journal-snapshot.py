#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""boot-journal-snapshot — one journal per boot, archived on the USB stick (F39).

The 2026-12-02 storm showed the other half of the journald problem: even with a
persistent store, the boot that just died is only half-written (journald syncs
every 5 min by default), and the entries the box never lived long enough to
flush are gone for good. What *is* complete is the journal of the boot before —
so at every start this one-shot copies the previous boot's whole journal to the
stick and records the boot itself in a counter file:

  <stick>/boots/boot-<previous boot id>.log   full `journalctl -b -1` (short-iso)
  <stick>/boots/boot-list.log                 one line per boot: epoch, boot id,
                                              snapshot file or "no journal kept"

The counter line is written with the *current* boot id, so the stick keeps an
independent boot history even if the SD card's state ever goes bad — the same
lesson the F39 boot guard learned, on a second, physically separate medium.

Cheap on purpose: one read + one write per boot on a 3.6 GB stick with 3.5 GB
free, snapshots pruned to the newest KEEP (default 12, ~a month of boots).

Env overrides (testing / field tuning): BJS_OUT_DIR, BJS_JOURNALCTL, BJS_KEEP.
"""
import glob
import re
import json
import os
import subprocess
import sys
import time

OUT_DIR = os.environ.get("BJS_OUT_DIR", "/var/log/piupsmonitor-logs/boots")
JOURNALCTL = os.environ.get("BJS_JOURNALCTL", "/usr/bin/journalctl")
BOOT_ID_FILE = "/proc/sys/kernel/random/boot_id"
KEEP = int(os.environ.get("BJS_KEEP", "12"))

SNAP_RE = re.compile(r"^boot-[0-9a-f]{12}\.log$")


def log(msg):
    print(f"[boot-journal-snapshot] {msg}", file=sys.stderr, flush=True)


def read_first_line(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.readline().strip()
    except OSError:
        return ""


def previous_boot_id():
    """Boot id of the boot before this one ("" when the journal has none).

    Field name with a twist: systemd 257 (Debian 13 on this box) prints the boot
    id of a `-b -1` entry as `_BOOT_ID` - one underscore - while journalctl's own
    driver lines carry `__BOOT_ID`. Reading only the double form silently made
    this service report "no previous boot" on a box whose journal was perfectly
    readable. Both spellings are accepted.
    """
    try:
        p = subprocess.run([JOURNALCTL, "-b", "-1", "--no-pager", "-o", "json",
                            "--lines", "1"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        log(f"journalctl probe failed: {exc}")
        return ""
    for line in p.stdout.splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        bid = rec.get("_BOOT_ID") or rec.get("__BOOT_ID") or ""
        if bid:
            return bid
    return ""


def snapshot_files(out_dir):
    """Only the journal snapshots, never the counter file.

    `boot-*.log` would also match `boot-list.log`, the one-line-per-boot counter.
    Counting it as a snapshot makes KEEP off by one, and at a small KEEP (the test
    uses 2) the counter file is old enough at prune time to become the victim -
    the counter history would then silently restart. Pin the snapshot name
    instead: boot-<12 hex chars of the boot id>.log.
    """
    return [p for p in glob.glob(os.path.join(out_dir, "boot-*.log"))
            if SNAP_RE.match(os.path.basename(p))]


def prune(out_dir):
    # name as tie breaker: some filesystems store mtime only per second, and then
    # the oldest-file choice must not depend on directory order
    files = sorted(snapshot_files(out_dir),
                   key=lambda f: (os.path.getmtime(f), os.path.basename(f)))
    while len(files) > KEEP:
        victim = files.pop(0)
        try:
            os.remove(victim)
            log(f"pruned {victim}")
        except OSError:
            break


def main():
    now_epoch = int(time.time())
    boot = read_first_line(BOOT_ID_FILE).replace("-", "")[:12]
    if not os.path.isdir(os.path.dirname(OUT_DIR)):
        log(f"stick not mounted ({os.path.dirname(OUT_DIR)} missing) - nothing to do")
        return 0
    os.makedirs(OUT_DIR, exist_ok=True)
    prev = previous_boot_id()
    name = "-"
    if prev:
        name = f"boot-{prev[:12]}.log"
        dst = os.path.join(OUT_DIR, name)
        try:
            with open(dst, "w", encoding="utf-8", errors="replace") as out:
                p = subprocess.run([JOURNALCTL, "-b", "-1", "--no-pager",
                                    "-o", "short-iso"], stdout=out, timeout=300)
            if p.returncode == 0:
                log(f"wrote {name}")
            else:
                log(f"journalctl -b -1 rc={p.returncode} - keeping empty {name}")
        except (OSError, subprocess.SubprocessError) as exc:
            log(f"snapshot failed: {exc}")
            name = "no journal kept"
        prune(OUT_DIR)
    else:
        log("no previous boot in the journal (first boot after install?)")
    list_path = os.path.join(OUT_DIR, "boot-list.log")
    try:
        with open(list_path, "a", encoding="utf-8") as f:
            f.write(f"{now_epoch} boot={boot} snapshot={name}\n")
            f.flush()
            os.fsync(f.fileno())
    except OSError as exc:
        log(f"boot-list.log not writable: {exc}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
