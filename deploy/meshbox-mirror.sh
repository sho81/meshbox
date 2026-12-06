#!/bin/bash
# SPDX-License-Identifier: MIT
# F44 — bootable mirror of the meshbox onto the second USB disk, run by hand first
# and by a systemd timer later (plan: DK0MAV-Vollspiegel-Backup-Plan-F44.md, Baustein A).
#
# What this is: a partition-accurate copy of the running system onto the 14.4 GB
# stick that sits in the same box — boot chain on p1, Linux root on p2 — so that a
# dead SD card means "pull the card, power cycle", not "rebuild by hand".
#
# Why not the tools that already exist:
#  * "SD Card Copier" (pi-sdclone) is not installed here and is GUI-only; the old
#    copy on this stick came from another machine with a card reader.
#  * rpi-clone: last push 2026-03, i.e. a dead dependency we would have to nurse.
#  * raw `dd` of the whole source disk: the source root partition is 7.0 GB and the
#    target's is 13.9 GB, so a raw copy would re-install the SMALL partition table
#    and leave 6.9 GB unused — and it would copy a live, mid-write Ext4.
#  * a filesystem copy (rsync) gets a cleanly created Ext4 instead, and it is the
#    only method whose result can be checked by the file system checker itself.
#
# Why the target needs exactly two partitions (measured 2026-12-05 on this box):
#  * p1 vfat: the Pi first-stage chain — bootcode.bin, start*.elf/fixup*.dat, every
#    DTB, config.txt, cmdline.txt, kernel8.img, initramfs8. The SoC boot ROM reads
#    FAT only; it cannot read Ext4, so this partition cannot be merged into p2.
#  * p2 Ext4: the Linux root — 5.4 GB, 176k files, and it needs owner/mode, symlinks,
#    hard links, xattrs and a journal, which FAT cannot express.
#  * the msdos disk signature plus partition number IS the boot contract: PARTUUID
#    = <signature>-<number>. The target's cmdline.txt must name the TARGET's
#    signature, and its fstab must too, or the mirror pulls the source's root.
#  * two media must never share a filesystem UUID or a FAT volume ID. Before the first
#    --init on this box, /dev/disk/by-uuid/<root uuid> pointed at the MIRROR, not at
#    the live root — both carried the same UUID. --init re-creates both file systems
#    with fresh IDs and distinct labels; sync then refuses to run while they collide
#    again. Everything here addresses partitions by /dev/<name>, never by UUID.
#
# Modes (all idempotent, all safe to interrupt — the source is only ever read):
#   --check                    gates + identity facts, writes nothing        rc 0/1
#   --layout --yes             DESTROY: rewrite the TARGET DISK's partition table
#                              into the two-partition shape (a virgin stick straight
#                              out of the packet has one FAT partition, and the Pi
#                              boot contract needs p1 FAT + p2 Ext4)
#   --init --yes               DESTROY: wipefs + mkfs the two target parts
#   --sync                     the mirror run (default when no mode is given)
#   --fixup                    rewrite cmdline.txt + fstab on the target (mounts it
#   --verify                   prove the boot chain on the target    as needed)
#   --selftest                 print the overridable variables
#
# Never here: any shutdown/poweroff/halt verb (F37 policy — the box only ever
# reboots), any write of data to a whole disk device, any mount by UUID, and any
# fstab entry for the target: the mirror must stay unmounted by default, otherwise
# a sick target can slow down or hang the box's own boot. The one exception is
# --layout, which writes a partition table (not data) to $DST_DISK: it is a separate
# mode, it needs --yes, it re-runs every gate that keeps the running system out of
# reach (live root, mounted target, too little room, rescue storm, unsettled boot),
# and it refuses a disk that already has the two-partition shape.

set -u

# --- every path is overridable so the regression suite (tests/test-f44.py) can run
# --- this real script against temp trees and fake devices, without root.
SRC_ROOT_DEV=${MESHBOX_MIRROR_SRC_ROOT:-/dev/mmcblk0p2}
SRC_BOOT_DEV=${MESHBOX_MIRROR_SRC_BOOT:-/dev/mmcblk0p1}
DST_DISK=${MESHBOX_MIRROR_DST_DISK:-/dev/sdb}
DST_BOOT_DEV=${MESHBOX_MIRROR_DST_BOOT:-/dev/sdb1}
DST_ROOT_DEV=${MESHBOX_MIRROR_DST_ROOT:-/dev/sdb2}
SRC_BOOT_MNT=${MESHBOX_MIRROR_SRC_BOOT_MNT:-/boot/firmware}
MNT_BOOT=${MESHBOX_MIRROR_BOOT_MNT:-/mnt/mirror-boot}
MNT_ROOT=${MESHBOX_MIRROR_ROOT_MNT:-/mnt/mirror-root}
STATE=${MESHBOX_MIRROR_STATE:-/var/lib/meshcore/mirror-latest.json}
LOCK=${MESHBOX_MIRROR_LOCK:-/var/lock/meshbox-mirror.lock}
RESCUE_LOCK=${MESHBOX_MIRROR_RESCUE_LOCK:-/var/lib/meshcore/rescue.lock}
BOOT_HISTORY=${MESHBOX_MIRROR_BOOT_HISTORY:-/var/lib/meshcore/boot-history.json}
ENGINE=${MESHBOX_MIRROR_ENGINE:-/usr/local/bin/mesh-neighbors.py}
BOX_CONFIG=${MESHBOX_MIRROR_BOX_CONFIG:-/usr/local/bin/box-config.json}
RECORD_REL=${MESHBOX_MIRROR_RECORD_DIR:-var/backups/meshbox-mirror}   # inside the mirror
LOG_DIR=${MESHBOX_MIRROR_LOG_DIR:-/var/log}
HEADROOM_MB=${MESHBOX_MIRROR_HEADROOM_MB:-1024}
MIN_UPTIME_S=${MESHBOX_MIRROR_MIN_UPTIME_S:-600}
RSYNC_OPTS=${MESHBOX_MIRROR_RSYNC_OPTS:--aHAXx --delete}
SBLK=/usr/sbin/blkid
MKFS_EXT4=/usr/sbin/mkfs.ext4
MKFS_FAT=/usr/sbin/mkfs.fat
WIPEFS=/usr/sbin/wipefs
PARTED=${MESHBOX_MIRROR_PARTED:-/usr/sbin/parted}
# The target geometry --layout writes. 8 MiB of loose start, 512 MiB of FAT: the same
# shape the source card has, so the mirror's PARTUUID-<n> contract holds identically.
P1_START_MIB=${MESHBOX_MIRROR_P1_START_MIB:-8}
P1_SIZE_MIB=${MESHBOX_MIRROR_P1_SIZE_MIB:-512}
E2FSCK=/usr/sbin/e2fsck
FSCK_FAT=/usr/sbin/fsck.fat
BOOT_LABEL=${MESHBOX_MIRROR_BOOT_LABEL:-MIRRORBOOT}      # deliberately NOT "bootfs"
ROOT_LABEL=${MESHBOX_MIRROR_ROOT_LABEL:-rootfs-mirror}   # deliberately NOT "rootfs"
# The target may also be named by the box's own config file — the same JSON the engine
# reads. Why: the systemd drop-in covers the timer, but it does not cover the command an
# operator types by hand, and --verify ("is this mirror bootable?") is exactly that
# command. Measured 2026-12-06 on a box whose stick is sda: a hand-typed --verify looked
# for /dev/sdb1 and failed, which is the worst possible moment to learn it.
#   box-config.json keys:  mirror_dst_disk, mirror_dst_boot, mirror_dst_root
# An explicit MESHBOX_MIRROR_* environment still wins, so the units and the regression
# suite keep their behaviour. Configured device names must start with /dev/; anything
# else is ignored rather than guessed, and a disk without partitions derives <disk>1 and
# <disk>2, because a disk and its partitions coming from different places is a bug.
box_target_cfg() {
    [[ -r $BOX_CONFIG ]] || return 0
    python3 -c '
import json, sys
try:
    cfg = json.load(open(sys.argv[1]))
except Exception:
    sys.exit(0)
for key in ("mirror_dst_disk", "mirror_dst_boot", "mirror_dst_root"):
    v = cfg.get(key)
    print(v if isinstance(v, str) and v.startswith("/dev/") else "")
' "$BOX_CONFIG" 2>/dev/null || true
}
if ! [[ -v MESHBOX_MIRROR_DST_DISK ]] && ! [[ -v MESHBOX_MIRROR_DST_BOOT ]] \
        && ! [[ -v MESHBOX_MIRROR_DST_ROOT ]]; then
    read -r cfg_disk cfg_boot cfg_root <<<"$(box_target_cfg)"
    if [[ -n ${cfg_disk:-} ]]; then
        DST_DISK=$cfg_disk
        DST_BOOT_DEV=${cfg_boot:-${cfg_disk}1}
        DST_ROOT_DEV=${cfg_root:-${cfg_disk}2}
    else
        [[ -n ${cfg_boot:-} ]] && DST_BOOT_DEV=$cfg_boot
        [[ -n ${cfg_root:-} ]] && DST_ROOT_DEV=$cfg_root
    fi
fi
# The two target PARTUUIDs are normally read from the devices. They can also be given
# by hand, which is what makes --fixup/--verify testable without root and what lets
# the same files be repaired while the stick hangs in another machine's card reader.
DST_BOOT_PUUID=${MESHBOX_MIRROR_BOOT_PARTUUID:-}
DST_ROOT_PUUID=${MESHBOX_MIRROR_ROOT_PARTUUID:-}

note() { echo "${0##*/}: $*" >&2; }

# ------------------------------------------------------------------ identity facts
# All of them are read, never assumed. A PARTUUID is only trusted in the msdos form
# <8 hex>-<number>, because that string is written into the target's boot files.
puuid_ok() { [[ $1 =~ ^[0-9a-fA-F]{8}-[0-9]+$ ]]; }

uuid_of() { "$SBLK" -s UUID -o value "$1" 2>/dev/null || true; }
# For vfat the volume ID is what blkid reports as UUID; ext4 also has a serial, but
# a FAT boot partition does not — so both media are compared by their blkid UUID.
puuid_of() { "$SBLK" -s PARTUUID -o value "$1" 2>/dev/null || true; }
label_of() { "$SBLK" -s LABEL -o value "$1" 2>/dev/null || true; }
size_of() { lsblk -b -n -o SIZE "$1" 2>/dev/null | head -1 | tr -d ' '; }
pkname_of() { lsblk -n -o PKNAME "$1" 2>/dev/null | head -1 | tr -d ' '; }
fs_type_of() { "$SBLK" -s TYPE -o value "$1" 2>/dev/null || true; }

# The gates. Every one of them answers "could this run damage the running system or
# produce a mirror that lies about itself?" — a mirror that is wrong is worse than
# no mirror, because it is trusted.
evaluate_gates() {
    local root_src=$1 dst_disk=$2 root_disk=$3 dst_root_size=$4 src_used=$5
    local src_root_uuid=$6 dst_root_uuid=$7 src_boot_id=$8 dst_boot_id=$9
    local dst_boot_fs=${10} dst_root_fs=${11} rescue=${12} uptime_s=${13:-0}
    local dst_mounted=${14:-}
    local mode=${15:-sync}
    local bad=()
    [[ -n $root_disk && $root_disk != "$dst_disk" ]] \
        || bad+=("the live root sits on $dst_disk — refusing to mirror onto itself")
    (( dst_root_size > src_used + HEADROOM_MB * 1024 * 1024 )) \
        || bad+=("$DST_ROOT_DEV (${dst_root_size} B) cannot hold ${src_used} B plus ${HEADROOM_MB} MB headroom")
    [[ -z $dst_mounted ]] || bad+=("$DST_ROOT_DEV is mounted on $dst_mounted — unmount it first")
    [[ -n $src_used && -n $dst_root_size ]] || bad+=("cannot read the size of / or of $DST_ROOT_DEV")
    [[ $rescue != yes ]] || bad+=("a rescue lock is set (boot storm, F39) — not now")
    (( uptime_s >= MIN_UPTIME_S )) \
        || bad+=("uptime ${uptime_s} s < ${MIN_UPTIME_S} s — the box has just booted or is rebooting")
    if command -v pgrep >/dev/null 2>&1 \
        && (pgrep -x dpkg >/dev/null 2>&1 || pgrep -x apt >/dev/null 2>&1 \
            || pgrep -x apt-get >/dev/null 2>&1); then
        bad+=("dpkg/apt is running — a half-installed package set is not a mirror")
    fi
    # --init is the way OUT of a collision: the mirror that was cloned with a card
    # reader carries the source's ext4 UUID and FAT volume ID, and insisting they
    # differ before re-creating the file systems would make the tool unable to fix
    # the one state it exists for. Everything else still has to hold.
    if [[ $mode != init ]]; then
        [[ $dst_boot_fs == vfat ]] || bad+=("$DST_BOOT_DEV is not vfat (${dst_boot_fs:-nothing})")
        [[ $dst_root_fs == ext4 ]] || bad+=("$DST_ROOT_DEV is not ext4 (${dst_root_fs:-nothing})")
        [[ -n $dst_root_uuid && $dst_root_uuid != "$src_root_uuid" ]] \
            || bad+=("$DST_ROOT_DEV and $SRC_ROOT_DEV share the UUID ${dst_root_uuid:-none} — run --init")
        [[ -n $src_boot_id && $src_boot_id != "$dst_boot_id" ]] \
            || bad+=("$DST_BOOT_DEV and $SRC_BOOT_DEV share the boot volume ID ${dst_boot_id:-none} — run --init")
    fi
    if ((${#bad[@]})); then
        printf 'gate: refuse: %s\n' "${bad[@]}" >&2
        return 1
    fi
    return 0
}

# The --layout gates. Rewriting a partition table is the most destructive thing this
# script can do, so these are stricter than the sync gates, not a relaxed copy: the
# target disk must not be the disk the box boots on, must not be mounted anywhere
# (a desktop auto-mount is enough to fail them — see the udev rule in deploy/), must
# be big enough for the running system plus headroom plus its own boot partition, and
# must not already carry the two-partition shape (that case is --init's business, and
# silently repartitioning a stick that already looks right is how data disappears).
evaluate_layout_gates() {
    local root_disk=$1 dst_disk=$2 disk_size=$3 src_used=$4 rescue=$5
    local uptime_s=${6:-0} mounted=${7:-} shape=${8:-no}
    local bad=()
    [[ -n $root_disk && $root_disk != "$dst_disk" ]] \
        || bad+=("the live root sits on $dst_disk — that disk is not a mirror target")
    [[ $shape != yes ]] \
        || bad+=("$DST_DISK already has $DST_BOOT_DEV/$DST_ROOT_DEV — layout done, --init --yes is the step you want")
    [[ -z $mounted ]] \
        || bad+=("$dst_disk is mounted at $mounted — unmount it first (udisksctl unmount -b <partition>); the mirror mounts the target itself")
    (( disk_size > src_used + (HEADROOM_MB + P1_SIZE_MIB) * 1024 * 1024 )) \
        || bad+=("$dst_disk (${disk_size} B) cannot hold ${src_used} B plus ${HEADROOM_MB} MB headroom and a ${P1_SIZE_MIB} MiB boot partition")
    [[ $rescue != yes ]] || bad+=("rescue lock present (F39 boot storm) — no layout work while the box is in a storm")
    (( uptime_s >= MIN_UPTIME_S )) \
        || bad+=("uptime ${uptime_s}s < ${MIN_UPTIME_S}s — the box has not settled yet")
    if ((${#bad[@]})); then
        printf 'layout: refuse: %s\n' "${bad[@]}" >&2
        return 1
    fi
    return 0
}

collect_facts() {
    SRC_ROOT_UUID=$(uuid_of "$SRC_ROOT_DEV")
    DST_ROOT_UUID=$(uuid_of "$DST_ROOT_DEV")
    SRC_BOOT_ID=$(uuid_of "$SRC_BOOT_DEV")
    DST_BOOT_ID=$(uuid_of "$DST_BOOT_DEV")
    [[ -n $DST_BOOT_PUUID ]] || DST_BOOT_PUUID=$(puuid_of "$DST_BOOT_DEV")
    [[ -n $DST_ROOT_PUUID ]] || DST_ROOT_PUUID=$(puuid_of "$DST_ROOT_DEV")
    DST_BOOT_FS=$(fs_type_of "$DST_BOOT_DEV")
    DST_ROOT_FS=$(fs_type_of "$DST_ROOT_DEV")
    SRC_USED=$(df -B1 --output=used / 2>/dev/null | tail -1 | tr -d ' ')
    ROOT_SRC=$(findmnt -n -o SOURCE / 2>/dev/null || true)
    ROOT_DISK=$(pkname_of "${ROOT_SRC:-/dev/null}")
    DST_DISK_NAME=${DST_DISK#/dev/}
    RESCUE=no; [[ -e $RESCUE_LOCK ]] && RESCUE=yes
    UPTIME_S=$(awk '{print int($1)}' /proc/uptime 2>/dev/null || echo 0)
    DST_ROOT_SIZE=$(size_of "$DST_ROOT_DEV")
    DST_DISK_SIZE=$(size_of "$DST_DISK")
    # the target must be unmounted while we look at it: a stale mount from an earlier
    # interrupted run would make rsync write through a mount we do not control
    DST_MOUNTED=$(findmnt -n -o TARGET "$DST_ROOT_DEV" 2>/dev/null | tr '\n' ',' | sed 's/,$//')
    local boot_mnt_now
    boot_mnt_now=$(findmnt -n -o TARGET "$DST_BOOT_DEV" 2>/dev/null | tr '\n' ',' | sed 's/,$//')
    [[ -z $DST_MOUNTED ]] && DST_MOUNTED=$boot_mnt_now
}

run_gates() {
    local mode=${1:-sync}
    collect_facts
    [[ -b $DST_DISK ]] || { note "$DST_DISK is not a block device (stick unplugged?)"; return 1; }
    if [[ $mode == layout ]]; then
        local shape=no mnt="" p t
        [[ -b $DST_BOOT_DEV && -b $DST_ROOT_DEV ]] && shape=yes
        for p in $(lsblk -n -o NAME "$DST_DISK" 2>/dev/null); do
            t=$(findmnt -n -o TARGET "/dev/$p" 2>/dev/null | tr '\n' ',' | sed 's/,$//')
            [[ -n $t ]] && mnt+="/dev/$p:$t,"
        done
        evaluate_layout_gates "$ROOT_DISK" "$DST_DISK_NAME" "${DST_DISK_SIZE:-0}" \
            "${SRC_USED:-0}" "$RESCUE" "$UPTIME_S" "${mnt%,}" "$shape" || return 1
        return 0
    fi
    [[ -b $DST_BOOT_DEV && -b $DST_ROOT_DEV ]] \
        || { note "$DST_DISK has no $DST_BOOT_DEV/$DST_ROOT_DEV - the two-partition layout is missing (meshbox-mirror.sh --layout --yes creates it; that destroys the stick)"; return 1; }
    evaluate_gates "$ROOT_SRC" "$DST_DISK_NAME" "$ROOT_DISK" "${DST_ROOT_SIZE:-0}" \
        "${SRC_USED:-0}" "$SRC_ROOT_UUID" "$DST_ROOT_UUID" "$SRC_BOOT_ID" \
        "$DST_BOOT_ID" "$DST_BOOT_FS" "$DST_ROOT_FS" "$RESCUE" "$UPTIME_S" \
        "$DST_MOUNTED" "$mode" || return 1
    puuid_ok "$DST_ROOT_PUUID" || { note "no usable PARTUUID on $DST_ROOT_DEV"; return 1; }
    puuid_ok "$DST_BOOT_PUUID" || { note "no usable PARTUUID on $DST_BOOT_DEV"; return 1; }
    return 0
}

show_facts() {
    cat <<EOF
source root : $SRC_ROOT_DEV  fs=$(fs_type_of "$SRC_ROOT_DEV") uuid=$SRC_ROOT_UUID  used=${SRC_USED:-?} B
source boot : $SRC_BOOT_DEV  fs=$(fs_type_of "$SRC_BOOT_DEV") volume_id=${SRC_BOOT_ID:-none} label=$(label_of "$SRC_BOOT_DEV")  at $SRC_BOOT_MNT
target disk : $DST_DISK (${DST_DISK_NAME})
target boot : $DST_BOOT_DEV  partuuid=$DST_BOOT_PUUID volume_id=${DST_BOOT_ID:-none} label=$(label_of "$DST_BOOT_DEV") size=$(size_of "$DST_BOOT_DEV")
target root : $DST_ROOT_DEV  partuuid=$DST_ROOT_PUUID uuid=$DST_ROOT_UUID label=$(label_of "$DST_ROOT_DEV") size=$(size_of "$DST_ROOT_DEV")
live root on: ${ROOT_SRC:-unknown} (disk ${ROOT_DISK:-unknown})   rescue=${RESCUE}  uptime=${UPTIME_S}s  target mounted at: ${DST_MOUNTED:-nothing}
EOF
}

# --- target boot files --------------------------------------------------------
# Both rewrites run INSIDE already mounted trees, which is what makes them testable
# without root, and both are idempotent: running them twice leaves the same bytes.
# A file whose layout is not understood is refused instead of guessed at.
fixup() {
    python3 - "$MNT_BOOT" "$MNT_ROOT" "$DST_BOOT_PUUID" "$DST_ROOT_PUUID" <<'PY'
import os, re, sys

boot_mnt, root_mnt, boot_pu, root_pu = sys.argv[1:5]
ok_token = re.compile(r"\A[0-9a-f]{8}-[0-9]+\Z")
if not (ok_token.match(boot_pu) and ok_token.match(root_pu)):
    sys.exit("fixup: target PARTUUIDs unusable: %r / %r" % (boot_pu, root_pu))

def write(path, text):
    tmp = path + ".meshbox-tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)

# cmdline.txt is exactly one line; only the root= token may change.
cmd = os.path.join(boot_mnt, "cmdline.txt")
try:
    raw = open(cmd, encoding="utf-8").read()
except OSError as exc:
    sys.exit("fixup: cannot read %s: %s" % (cmd, exc))
new, n = re.subn(r"(^|\s)root=PARTUUID=[0-9a-fA-F]{8}-[0-9]+",
                 lambda m: m.group(1) + "root=PARTUUID=" + root_pu, raw.rstrip("\n"))
if n == 0:
    sys.exit("fixup: %s has no root=PARTUUID= token - unknown layout, refusing" % cmd)
left = [t for t in re.findall(r"root=PARTUUID=([0-9a-fA-F]{8}-[0-9]+)", new) if t != root_pu]
if left:
    sys.exit("fixup: %s still names another root: %s" % (cmd, left))
write(cmd, new + "\n")
print("fixup: cmdline.txt -> root=PARTUUID=%s" % root_pu)

# fstab: each PARTUUID line is retargeted by its own file system type, so the order
# of the lines and the third column (which also holds the mount options of a vfat
# line) decide, never the position in the file.
fst = os.path.join(root_mnt, "etc", "fstab")
try:
    lines = open(fst, encoding="utf-8").read().splitlines(True)
except OSError as exc:
    sys.exit("fixup: cannot read %s: %s" % (fst, exc))
seen = {"vfat": 0, "ext4": 0}
out = []
for line in lines:
    fields = line.split()
    if len(fields) >= 3 and fields[0].startswith("PARTUUID="):
        token = fields[0][len("PARTUUID="):]
        fstype = fields[2]
        target = boot_pu if fstype == "vfat" else root_pu if fstype == "ext4" else None
        if target is None:
            sys.exit("fixup: %s has a PARTUUID line of file system type %r - refusing"
                     % (fst, fstype))
        if token != target:
            line = line.replace("PARTUUID=" + token, "PARTUUID=" + target, 1)
        seen[fstype] += 1
    out.append(line)
if not (seen["vfat"] and seen["ext4"]):
    sys.exit("fixup: %s needs one vfat and one ext4 PARTUUID line, saw %s" % (fst, seen))
write(fst, "".join(out))
print("fixup: fstab -> /boot/firmware PARTUUID=%s, / PARTUUID=%s (stick/other lines kept)"
      % (boot_pu, root_pu))
PY
}

# --- boot chain inside the mounted trees (proof, not belief) ------------------
verify_chain() {
    local missing=() f
    for f in bootcode.bin config.txt cmdline.txt; do
        [[ -f $MNT_BOOT/$f ]] || missing+=("boot/$f")
    done
    ls "$MNT_BOOT"/start*.elf >/dev/null 2>&1 || missing+=("boot/start*.elf (GPU firmware)")
    ls "$MNT_BOOT"/kernel8.img >/dev/null 2>&1 || missing+=("boot/kernel8.img")
    ls "$MNT_BOOT"/*.dtb >/dev/null 2>&1 || missing+=("boot/*.dtb")
    grep -q "root=PARTUUID=${DST_ROOT_PUUID}" "$MNT_BOOT/cmdline.txt" 2>/dev/null \
        || missing+=("cmdline.txt does not name PARTUUID=${DST_ROOT_PUUID}")
    grep -qE "^PARTUUID=${DST_ROOT_PUUID}[[:space:]]+/" "$MNT_ROOT/etc/fstab" 2>/dev/null \
        || missing+=("fstab does not mount PARTUUID=${DST_ROOT_PUUID} on /")
    [[ -f $MNT_ROOT/etc/machine-id ]] || missing+=("root/etc/machine-id")
    [[ -f $MNT_ROOT/usr/local/bin/mesh-neighbors.py ]] || missing+=("root/usr/local/bin/mesh-neighbors.py")
    if ((${#missing[@]})); then
        printf 'verify: missing: %s\n' "${missing[@]}" >&2
        return 1
    fi
    note "boot chain present: $(ls "$MNT_BOOT" | wc -l) files on p1, kernel $(ls "$MNT_BOOT"/kernel8.img)"
    return 0
}

# --- package identity inside the mirror, so a total loss is still reconstructable
write_record() {
    local rec="$MNT_ROOT/$RECORD_REL"
    mkdir -p "$rec" || { note "cannot create $rec"; return 1; }
    dpkg -l                    | gzip -9 > "$rec/pkglist-dpkg-l.txt.gz"      2>/dev/null || true
    apt-mark showmanual        | sort     > "$rec/apt-manual.txt"           2>/dev/null || true
    lsblk -b -o NAME,SIZE,TYPE,FSTYPE,PARTUUID,UUID,LABEL,MOUNTPOINT > "$rec/blocklayout.txt" 2>/dev/null
    "$SBLK" "$SRC_ROOT_DEV" "$SRC_BOOT_DEV" "$DST_ROOT_DEV" "$DST_BOOT_DEV" \
        > "$rec/blkid.txt" 2>/dev/null || true
    sha256sum "$ENGINE" "$BOX_CONFIG" /etc/fstab "$SRC_BOOT_MNT/cmdline.txt" \
              /etc/crontab /root/crontab 2>/dev/null > "$rec/sha256sums.txt" || true
    { echo "mirror created $(date -u '+%Y-%m-%d %H:%M:%S UTC') by ${0##*/}"
      echo "engine md5: $(md5sum "$ENGINE" 2>/dev/null | cut -d' ' -f1)"
      echo "dpkg packages installed: $(dpkg -l 2>/dev/null | grep -c '^ii')"
      echo "kernel running: $(uname -r)"
    } > "$rec/README-current.txt"
    return 0
}

write_manifest() {
    local ok=$1 detail=$2
    mkdir -p "$(dirname "$STATE")" 2>/dev/null || true
    python3 - "$STATE" "$ok" "$detail" <<'PY' || note "manifest write failed"
import hashlib, json, os, sys, time
out, ok, detail = sys.argv[1:4]
def md5(p):
    try:
        return hashlib.md5(open(p, "rb").read()).hexdigest()
    except OSError:
        return None
def sha(p):
    try:
        return hashlib.sha256(open(p, "rb").read()).hexdigest()[:32]
    except OSError:
        return None
env = os.environ
data = {
    "schema": 1,
    "epoch": int(time.time()),
    "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    "ok": ok == "1",
    "detail": detail,
    "durations_s": json.loads(env.get("MIRROR_DURATIONS", "{}")),
    "target": {
        "disk": env.get("DST_DISK"), "boot_dev": env.get("DST_BOOT_DEV"),
        "root_dev": env.get("DST_ROOT_DEV"), "boot_partuuid": env.get("DST_BOOT_PUUID"),
        "root_partuuid": env.get("DST_ROOT_PUUID"), "root_uuid": env.get("DST_ROOT_UUID"),
        "root_bytes": int(env["DST_ROOT_SIZE"]) if env.get("DST_ROOT_SIZE") else None,
    },
    "rsync": {"passes": env.get("RSYNC_RCS", "").split(),
              "ok": env.get("RSYNC_FAILED", "1") == "0"},
    "fsck": {"root_rc": int(env.get("FSCK_ROOT_RC", -1)),
             "boot_rc": int(env.get("FSCK_BOOT_RC", -1)),
             "ok": env.get("FSCK_OK") == "1"},
    "source": {
        "root_used_bytes": int(env["SRC_USED"]) if env.get("SRC_USED") else None,
        "root_uuid": env.get("SRC_ROOT_UUID"),
        "engine_md5": md5(env.get("ENGINE", "")),
        "box_config_sha256": sha(env.get("BOX_CONFIG", "")),
        "packages_installed": int(env.get("PKG_COUNT")) if env.get("PKG_COUNT") else None,
        "kernel": os.uname().release,
    },
    "record_dir": "/" + env.get("RECORD_REL", ""),
}
tmp = out + ".part"
with open(tmp, "w", encoding="utf-8") as f:
    json.dump(data, f, indent=1, sort_keys=True)
    f.write("\n"); f.flush(); os.fsync(f.fileno())
os.replace(tmp, out)
PY
}

mount_both() {
    mkdir -p "$MNT_BOOT" "$MNT_ROOT"
    mount "$DST_BOOT_DEV" "$MNT_BOOT" || { note "mount $DST_BOOT_DEV failed"; return 1; }
    mount "$DST_ROOT_DEV" "$MNT_ROOT" || { note "mount $DST_ROOT_DEV failed"; umount "$MNT_BOOT"; return 1; }
    return 0
}

umount_both() {
    local rc=0
    sync
    umount "$MNT_BOOT" || { note "umount $MNT_BOOT failed"; rc=1; }
    umount "$MNT_ROOT" || { note "umount $MNT_ROOT failed"; rc=1; }
    return $rc
}

# --verify and --fixup work on a stick that normally is NOT mounted - that is the
# state it lives in, and exactly the state an operator wants to check. So they mount
# it themselves. Only what we mounted gets unmounted again: a stick someone mounted
# by hand stays mounted.
WE_MOUNTED=0
mount_it_needed() {
    [[ -n $DST_MOUNTED ]] && return 0
    mount_both || { note "cannot mount $DST_BOOT_DEV/$DST_ROOT_DEV"; return 1; }
    WE_MOUNTED=1
    trap '[[ $WE_MOUNTED -eq 1 ]] && umount_both' EXIT INT TERM
    return 0
}

# A mirror nobody refreshed for a week is the failure mode of this whole feature, so
# --check reports the age of the last run as well. Information, not a gate: a fresh
# box legitimately has no manifest yet.
manifest_age_note() {
    [[ -r $STATE ]] || { note "no manifest at $STATE - this box has never been mirrored"; return 0; }
    local line
    line=$(python3 - "$STATE" <<'PY' 2>/dev/null || true
import json, sys, time
try:
    d = json.load(open(sys.argv[1]))
    print("last run: %.1f d ago (ok=%s, %s)"
          % ((time.time() - d.get("epoch", 0)) / 86400.0, d.get("ok"), d.get("utc")))
except Exception:
    pass
PY
)
    [[ -n $line ]] && note "$line"
    return 0
}

fsck_both() {
    # -n: never write, and -f: do not trust the "clean" flag. rc 0 = clean is the
    # only accepted answer: this is the measurable proof that the copy is a closed
    # file system, which is the whole argument for rsync over a raw live dd.
    FSCK_ROOT_RC=0; FSCK_BOOT_RC=0
    "$E2FSCK" -f -n "$DST_ROOT_DEV" >"$LOG_DIR/fsck-root.txt" 2>&1; FSCK_ROOT_RC=$?
    "$FSCK_FAT" -n "$DST_BOOT_DEV" >"$LOG_DIR/fsck-boot.txt" 2>&1; FSCK_BOOT_RC=$?
    [[ $FSCK_ROOT_RC -eq 0 && $FSCK_BOOT_RC -eq 0 ]] && FSCK_OK=1 || FSCK_OK=0
    export FSCK_ROOT_RC FSCK_BOOT_RC FSCK_OK
    note "fsck root rc=$FSCK_ROOT_RC boot rc=$FSCK_BOOT_RC (detail in $LOG_DIR)"
}

do_layout() {
    [[ $YES -eq 1 ]] || { note "--layout rewrites the partition table of $DST_DISK: add --yes to confirm the stick is disposable"; return 2; }
    local p1_end=$(( P1_START_MIB + P1_SIZE_MIB ))
    "$PARTED" -s "$DST_DISK" -- mklabel msdos \
        mkpart primary fat32 "${P1_START_MIB}MiB" "${p1_end}MiB" \
        set 1 lba on \
        mkpart primary "${p1_end}MiB" "100%" || { note "parted failed on $DST_DISK"; return 1; }
    partprobe "$DST_DISK" 2>/dev/null || true
    if command -v udevadm >/dev/null 2>&1; then
        timeout 15 udevadm settle 2>/dev/null || true
    fi
    note "partition table on $DST_DISK: p1 fat32 ${P1_SIZE_MIB} MiB (lba) at ${P1_START_MIB} MiB, p2 to the end"
    note "next: --init --yes builds the file systems with fresh IDs, then --sync copies"
    return 0
}

do_init() {
    [[ $YES -eq 1 ]] || { note "--init destroys everything on $DST_BOOT_DEV/$DST_ROOT_DEV: add --yes"; return 2; }
    "$WIPEFS" -a "$DST_BOOT_DEV" "$DST_ROOT_DEV" || { note "wipefs failed"; return 1; }
    "$MKFS_FAT"  -F 32 -n "$BOOT_LABEL" "$DST_BOOT_DEV" || { note "mkfs.fat failed"; return 1; }
    "$MKFS_EXT4" -q -L "$ROOT_LABEL" -m 1 "$DST_ROOT_DEV" || { note "mkfs.ext4 failed"; return 1; }
    collect_facts
    note "fresh file systems: p1 label $BOOT_LABEL volume_id=${DST_BOOT_ID:-none}, p2 label $ROOT_LABEL uuid=$DST_ROOT_UUID"
    note "PARTUUIDs kept (partition table untouched): $DST_BOOT_PUUID / $DST_ROOT_PUUID"
    return 0
}

RSYNC_RCS=""
RSYNC_FAILED=0

# One rsync pass with its return code remembered. A live source always loses a few
# files between the directory scan and the transfer (rc 24, the engine's own state
# files are the usual example) — that is a warning. Anything else means the copy is
# incomplete, and an incomplete copy that is reported as a backup is worse than none.
rsync_pass() {
    local label=$1 src=$2 dst=$3 rc
    shift 3
    rsync $RSYNC_OPTS "$@" "$src" "$dst" 2>>"$LOG_DIR/meshbox-mirror.log"
    rc=$?
    RSYNC_RCS="$RSYNC_RCS $label=$rc"
    if (( rc != 0 && rc != 24 )); then
        RSYNC_FAILED=1
        note "rsync $label returned $rc - the copy is incomplete"
    elif (( rc == 24 )); then
        note "rsync $label: some source files vanished during the run (rc 24, expected on a live system)"
    fi
    return 0
}

do_sync() {
    local t_boot1 t_root1 t_boot2 t_root2 t_all
    # the manifest is written by python3, so the facts collected for the gates have
    # to be exported on purpose instead of accidentally inherited
    export DST_DISK DST_BOOT_DEV DST_ROOT_DEV DST_BOOT_PUUID DST_ROOT_PUUID \
        DST_ROOT_UUID DST_ROOT_SIZE SRC_USED SRC_ROOT_UUID ENGINE BOX_CONFIG \
        RECORD_REL
    mkdir -p "$LOG_DIR" 2>/dev/null || true
    t_all=$SECONDS
    mount_both || { write_manifest 0 "mount failed"; return 1; }
    trap umount_both EXIT INT TERM
    t_boot1=$SECONDS; rsync_pass boot1 "$SRC_BOOT_MNT/" "$MNT_BOOT/" --exclude=/lost+found; t_boot1=$((SECONDS-t_boot1))
    t_root1=$SECONDS; rsync_pass root1 / "$MNT_ROOT/" --exclude=/lost+found --exclude="/$RECORD_REL/"; t_root1=$((SECONDS-t_root1))
    t_boot2=$SECONDS; rsync_pass boot2 "$SRC_BOOT_MNT/" "$MNT_BOOT/" --exclude=/lost+found; t_boot2=$((SECONDS-t_boot2))
    t_root2=$SECONDS; rsync_pass root2 / "$MNT_ROOT/" --exclude=/lost+found --exclude="/$RECORD_REL/"; t_root2=$((SECONDS-t_root2))
    write_record || { umount_both; write_manifest 0 "record write failed"; return 1; }
    fixup        || { umount_both; write_manifest 0 "boot-file rewrite failed"; return 1; }
    verify_chain || { umount_both; write_manifest 0 "boot chain incomplete"; return 1; }
    if ! umount_both; then trap - EXIT; write_manifest 0 "umount failed - fsck skipped"; return 1; fi
    trap - EXIT
    fsck_both
    PKG_COUNT=$(dpkg -l 2>/dev/null | grep -c '^ii')
    MIRROR_DURATIONS=$(printf '{"boot1":%d,"root1":%d,"boot2":%d,"root2":%d,"total":%d}' \
        "$t_boot1" "$t_root1" "$t_boot2" "$t_root2" $((SECONDS-t_all)))
    # write_manifest reads its numbers from the environment — every value set above
    # has to be exported, or the manifest silently records null (packages_installed
    # did exactly that until F47 showed the row on the page and it stayed empty).
    export MIRROR_DURATIONS RSYNC_RCS RSYNC_FAILED PKG_COUNT
    local ok=$FSCK_OK
    (( RSYNC_FAILED )) && ok=0
    write_manifest "$ok" "mirror run, rsync${RSYNC_RCS}, fsck root=$FSCK_ROOT_RC boot=$FSCK_BOOT_RC"
    note "done in $((SECONDS-t_all)) s, rsync_failed=$RSYNC_FAILED fsck ok=$FSCK_OK, manifest $STATE"
    return $RSYNC_FAILED
}

MODE=sync; YES=0
while (($#)); do
    case $1 in
        --check) MODE=check; shift ;;
        --init) MODE=init; shift ;;
        --layout) MODE=layout; shift ;;
        --sync) MODE=sync; shift ;;
        --fixup) MODE=fixup; shift ;;
        --verify) MODE=verify; shift ;;
        --yes) YES=1; shift ;;
        --selftest)
            grep -o 'MESHBOX_MIRROR_[A-Z][A-Z_]*' "${BASH_SOURCE[0]:-$0}" \
                | sort -u | sed 's/^/override: /'
            cat <<'SELFTEST'
usage: meshbox-mirror.sh [--check] [--layout --yes] [--init --yes] [--sync]
                         [--fixup] [--verify]
All devices, mount points, labels and thresholds are MESHBOX_MIRROR_* overridable so
tests/test-f44.py can drive this real script against temp trees without root.
SELFTEST
            exit 0 ;;
        *) echo "usage: ${0##*/} [--check|--layout --yes|--init --yes|--sync|--fixup|--verify]" >&2; exit 2 ;;
    esac
done

if [[ ${BASH_SOURCE[0]:-$0} != $0 ]]; then
    return 0        # sourced by the regression suite: definitions only, no action
fi

case $MODE in
    check) collect_facts; show_facts; manifest_age_note
           run_gates check && note "all gates pass"; exit $? ;;
    layout) run_gates layout || { show_facts; exit 1; }; do_layout; exit $? ;;
    init)  run_gates init || { collect_facts; show_facts; exit 1; }; do_init; exit $? ;;
    fixup) collect_facts; mount_it_needed || exit 1; fixup; exit $? ;;
    verify) collect_facts; mount_it_needed || exit 1; verify_chain; exit $? ;;
    sync)
        run_gates sync || { show_facts; exit 1; }
        exec 9>"$LOCK"
        flock -n 9 || { note "another mirror run holds $LOCK"; exit 1; }
        do_sync; exit $? ;;
esac
