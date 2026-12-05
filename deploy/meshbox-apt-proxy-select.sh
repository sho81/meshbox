#!/bin/bash
# SPDX-License-Identifier: MIT
# F41 — pick the apt proxy the DK0MAV meshbox can actually reach, write the apt
# drop-in, and record what was chosen so the dashboard can show it.
#
# Why this script exists (plan F41 § 2 + § 4 Schritt 3):
#  * apt has NO fallback list: `Acquire::http::Proxy' is a single value, so the
#    candidate has to be chosen before apt runs, not retried by apt;
#  * the right candidate depends on where the box physically stands: in this house
#    the LAN address of the cache host is ~40x faster and costs no radio time, at
#    the site's own LAN is somebody else's (198.51.101.0/24 in the plan's example,
#    ARP goes nowhere from there) and only a 44 address reaches anything;
#  * a 44 address at an endpoint can be re-assigned — then the stale candidate is
#    skipped and the page says so instead of apt failing silently.
#
# Usage (as root, INSIDE the maintenance window, before `apt-get update`):
#   meshbox-apt-proxy-select.sh                     probe + write + record  (rc 1 = nobody home)
#   meshbox-apt-proxy-select.sh --print             probe and print only, touch nothing
#   meshbox-apt-proxy-select.sh --note-index        after the update: record how fresh
#                                                   the fetched index is (no probing)
#   meshbox-apt-proxy-select.sh --cache-disk 42000  record the cache host's free MB
#
# Never a timer, never a unit: the radio link is loaded only when an update is
# intended, and the reboot policy (F37) stays the only thing that restarts the box.
#
# Tools: bash builtins + timeout + python3 — the box has bash, python3, curl, rsync
# but NO nc, no jq and no tc. `--cache-disk' takes a number the operator read on the
# cache host (`df -m /var/cache/apt-cacher-ng' there): the box cannot see that
# disk, and inventing a cross-host pull here would be plumbing nobody asked for.

set -u

CANDIDATES=${MESHBOX_APT_CANDIDATES:-/etc/meshbox/apt-proxy.conf}
DROPIN=${MESHBOX_APT_DROPIN:-/etc/apt/apt.conf.d/99-meshbox-hamcache}
STATE=${MESHBOX_APT_STATE:-/var/lib/meshcore/apt-proxy.json}
ARCHIVES=${MESHBOX_APT_ARCHIVES:-/var/log/piupsmonitor-logs/apt-archives}
LISTS=${MESHBOX_APT_LISTS:-/var/lib/apt/lists}
PROBE_TIMEOUT=${MESHBOX_APT_PROBE_TIMEOUT:-3}
CACHE_HOST=${MESHBOX_APT_CACHE_HOST:-cache host}

DRY_RUN=0 WANT_INDEX=0 CACHE_DISK=''
while (( $# )); do
    case $1 in
        --print) DRY_RUN=1; shift ;;
        --note-index) WANT_INDEX=1; shift ;;
        --cache-disk) CACHE_DISK=${2:-}; shift 2 ;;
        --selftest)
            cat <<'SELFTEST'
usage: MESHBOX_APT_CANDIDATES=<list> [MESHBOX_APT_STATE=<file>] \
       [MESHBOX_APT_DROPIN=<file>] [MESHBOX_APT_LISTS=<dir>] \
       meshbox-apt-proxy-select.sh [--print] [--note-index] [--cache-disk MB]
All paths are overridable by design: the regression suite (tests/test-f41.py) runs
this real script against unreachable and locally-listening candidates, without root.
SELFTEST
            exit 0 ;;
        *) echo "usage: ${0##*/} [--print] [--note-index] [--cache-disk MB]" >&2; exit 2 ;;
    esac
done

note() { echo "${0##*/}: $*" >&2; }
now_epoch=$(date -u +%s)
now_iso=$(date -u '+%Y-%m-%dT%H:%M:%SZ')

# --- index freshness: the evidence that the update path works at all -----------
# Newest `Date:' header among the fetched InRelease files, as YYYYMMDD. apt writes
# those files on a successful update, and the header is the archive's own stamp —
# so it shows how fresh the content is, not merely when it was last downloaded.
index_stamp() {
    python3 - "$LISTS" <<'PY' 2>/dev/null || true
import glob, os, re, sys
from datetime import timezone
from email.utils import parsedate_to_datetime
newest = None
for path in glob.glob(os.path.join(sys.argv[1], '*InRelease')):
    try:
        with open(path, 'rb') as f:
            head = f.read(4096)
    except OSError:
        continue
    m = re.search(rb'^Date:\s*(.+)$', head, re.M)
    if not m:
        continue
    try:
        when = parsedate_to_datetime(m.group(1).decode('utf-8', 'replace'))
    except Exception:
        continue
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    if newest is None or when > newest:
        newest = when
if newest is not None:
    print(newest.strftime('%Y%m%d'))
PY
}

# --- one writer for the state file --------------------------------------------
# Every field arrives as JSON text; the literal `KEEP' means "leave the stored value
# alone" — that is what lets --note-index / --cache-disk extend a record without
# forgetting the selection that was made minutes earlier. python3 does the JSON
# hygiene because the box has no jq and a hand-rolled second parser would be a
# second thing to keep honest.
write_state() {   # $1=selected $2=host $3=port $4=epoch $5=reachable $6=probes $7=index $8=cache_free
    python3 - "$STATE" "$now_iso" "$CACHE_HOST" "$CANDIDATES" "$PROBE_TIMEOUT" \
                    "$1" "$2" "$3" "$4" "$5" "$6" "$7" "$8" <<'PY'
import json, os, sys

(state_path, stamp, cache_host, cands, probe_timeout,
 selected, host, port, epoch, reachable, probes, index, cache_free) = sys.argv[1:14]

try:
    with open(state_path, encoding='utf-8') as f:
        st = json.load(f)
except (OSError, ValueError):
    st = {}
if not isinstance(st, dict):
    st = {}

KEEP = 'KEEP'

# explicit, boring merge (no clever loop: a wrong field is worse than ten lines)
if selected != KEEP:
    st["selected"] = json.loads(selected)
if host != KEEP:
    st["host"] = json.loads(host)
if port != KEEP:
    st["port"] = json.loads(port)
if epoch != KEEP:
    st["selected_epoch"] = json.loads(epoch)
if reachable != KEEP:
    st["reachable"] = json.loads(reachable)
if probes != KEEP:
    st["probes"] = json.loads(probes)
if index != KEEP:
    st["index_date"] = json.loads(index)
    st["index_stamped_utc"] = stamp
if cache_free != KEEP:
    st["cache_free_mb"] = json.loads(cache_free)

if st.get("selected") and reachable != 'false':
    st["selected_utc"] = stamp

st["schema"] = 1
st["cache_host"] = cache_host
st["candidates_file"] = cands
st["probe_timeout_s"] = int(probe_timeout)

tmp = state_path + '.tmp'
sdir = os.path.dirname(state_path)
if sdir:
    os.makedirs(sdir, exist_ok=True)
with open(tmp, 'w', encoding='utf-8') as f:
    json.dump(st, f, indent=2, sort_keys=True)
    f.write('\n')
    f.flush()
    os.fsync(f.fileno())
os.replace(tmp, state_path)
PY
}

# --- --note-index / --cache-disk: extend the record, probe nothing -------------
if (( WANT_INDEX )) || [[ -n $CACHE_DISK ]]; then
    if [[ ! -f $STATE ]]; then
        note "no $STATE yet — a selection run has to happen first"
        exit 2
    fi
    index_json=KEEP cache_free_json=KEEP
    if (( WANT_INDEX )); then
        idx=$(index_stamp)
        if [[ -z $idx ]]; then
            note "no Date: header under $LISTS — index age stays unknown"
            index_json=null
        else
            index_json="\"$idx\""
            note "index date $idx"
        fi
    fi
    if [[ -n $CACHE_DISK ]]; then
        if [[ ! $CACHE_DISK =~ ^[0-9]+$ ]]; then
            note "--cache-disk needs a number in MB, got '$CACHE_DISK'"; exit 2
        fi
        cache_free_json=$CACHE_DISK
        note "cache host free space: ${CACHE_DISK} MB"
    fi
    if (( DRY_RUN )); then
        echo "would merge index=$index_json cache_free_mb=$cache_free_json into $STATE"
        exit 0
    fi
    write_state KEEP KEEP KEEP KEEP KEEP KEEP "$index_json" "$cache_free_json" \
        || { note "cannot write $STATE"; exit 2; }
    exit 0
fi

# --- candidates ---------------------------------------------------------------
# One `host:port' per line, trailing comment allowed, order = priority.
declare -a CH CP
if [[ ! -f $CANDIDATES ]]; then
    note "candidate list $CANDIDATES is missing — install /etc/meshbox/apt-proxy.conf"
    exit 2
fi
while IFS= read -r line || [[ -n $line ]]; do
    line=${line%%#*}
    line=${line//[[:space:]]/}
    [[ -z $line ]] && continue
    host=${line%%:*}
    port=${line##*:}
    if [[ ! $host =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ || ! $port =~ ^[0-9]+$ ]]; then
        note "ignoring malformed candidate: $line"
        continue
    fi
    CH+=("$host"); CP+=("$port")
done < "$CANDIDATES"

if (( ${#CH[@]} == 0 )); then
    note "no usable candidate in $CANDIDATES — leaving $DROPIN as it is"
    exit 2
fi

# --- probe --------------------------------------------------------------------
probe() {         # one candidate, hard-stopped after PROBE_TIMEOUT seconds
    local rc
    ( timeout --preserve-status "$PROBE_TIMEOUT" bash -c \
        'exec 9<>/dev/tcp/"$1"/"$2"' _ "$1" "$2" ) 2>/dev/null
    rc=$?
    if (( rc == 127 )); then          # bash without compile-in /dev/tcp support
        ( timeout --preserve-status "$PROBE_TIMEOUT" bash -c \
            'python3 -c "import socket,sys; socket.create_connection((sys.argv[1], int(sys.argv[2])), 3)" "$1" "$2"' \
            _ "$1" "$2" ) 2>/dev/null
        rc=$?
    fi
    return $(( rc == 0 ? 0 : 1 ))
}

# --- previous selection (what the drop-in still points at when nobody answers) --
prev_host='' prev_port=''
if [[ -f $STATE ]]; then
    prev=$(python3 - "$STATE" <<'PY' 2>/dev/null || true
import json, sys
try:
    d = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:
    sys.exit(0)
if isinstance(d, dict) and d.get("host"):
    print("%s\t%s" % (d["host"], d.get("port") or ""))
PY
)
    if [[ -n ${prev:-} ]]; then
        prev_host=${prev%%$'\t'*}
        prev_port=${prev##*$'\t'}
    fi
fi

# --- select -------------------------------------------------------------------
sel=-1
declare -a PROBES=()
for i in "${!CH[@]}"; do
    if probe "${CH[$i]}" "${CP[$i]}"; then
        sel=$i
        PROBES+=("{\"host\":\"${CH[$i]}\",\"port\":${CP[$i]},\"reachable\":true}")
        for (( j = i + 1; j < ${#CH[@]}; j++ )); do
            PROBES+=("{\"host\":\"${CH[$j]}\",\"port\":${CP[$j]},\"reachable\":null}")
        done
        break
    fi
    PROBES+=("{\"host\":\"${CH[$i]}\",\"port\":${CP[$i]},\"reachable\":false}")
    note "candidate $i (${CH[$i]}:${CP[$i]}) unreachable after ${PROBE_TIMEOUT} s"
done

IFS=,; probes_json=${PROBES[*]:-}; unset IFS
idx=$(index_stamp)
if [[ -z $idx ]]; then index_json=null; else index_json="\"$idx\""; fi

write_dropin() {
    local tmp=$DROPIN.tmp
    {
        echo "# F41 — written by meshbox-apt-proxy-select.sh on $now_iso"
        echo "# (candidate ${CH[$1]}:${CP[$1]}; do not edit by hand, edit"
        echo "# /etc/meshbox/apt-proxy.conf instead). Window: run the selector,"
        echo "# then apt-get update. No https, no unattended upgrades here."
        echo "Acquire::http::Proxy \"http://${CH[$1]}:${CP[$1]}/\";"
        echo 'Acquire::http::Timeout "20";'
        echo 'Acquire::Retries "2";'
        echo 'Acquire::Languages "none";'
        echo "Dir::Cache::archives \"$ARCHIVES\";"
    } > "$tmp" || { note "cannot write $tmp"; return 1; }
    chmod 0644 "$tmp"
    mv -f "$tmp" "$DROPIN" || { note "cannot install $DROPIN"; rm -f "$tmp"; return 1; }
    # apt needs the archives dir to exist, and it must be on the USB stick: / has
    # ~1.4 GB free and the F37 gate wants 150 MB of that for itself.
    mkdir -p "$ARCHIVES" || note "cannot create $ARCHIVES (stick mounted?)"
    return 0
}

if (( sel >= 0 )); then
    if (( DRY_RUN )); then
        echo "selected ${CH[$sel]}:${CP[$sel]} (candidate $sel of ${#CH[@]}) "
        echo "index date: ${idx:-unknown} — nothing written (--print)"
        exit 0
    fi
    note "selected ${CH[$sel]}:${CP[$sel]} (candidate $sel of ${#CH[@]})"
    write_dropin "$sel" || exit 2
    write_state "\"${CH[$sel]}:${CP[$sel]}\"" "\"${CH[$sel]}\"" "${CP[$sel]}" \
                "$now_epoch" true "[$probes_json]" "$index_json" KEEP \
        || { note "cannot write $STATE (the page will show nothing)"; exit 2; }
    exit 0
fi

if (( DRY_RUN )); then
    echo "no candidate reachable — $DROPIN would be left as it is (--print)"
    exit 1
fi

# Nothing answered: keep the drop-in exactly as it is (the previous candidate costs a
# fast apt error, an empty one would silently download past the cache), warn on
# stderr and in the state file, and let the window see rc 1.
if [[ -n $prev_host ]]; then
    note "no candidate reachable — $DROPIN still points at ${prev_host}:${prev_port}"
    sel_host_json="\"$prev_host\"" sel_port_json=${prev_port:-null}
    sel_selected_json="\"${prev_host}:${prev_port}\""
else
    note "no candidate reachable and no previous selection — apt will go direct"
    sel_selected_json=null sel_host_json=null sel_port_json=null
fi
write_state "$sel_selected_json" "$sel_host_json" "$sel_port_json" null false \
            "[$probes_json]" "$index_json" KEEP \
    || { note "cannot write $STATE (the page will show nothing)"; exit 2; }
exit 1
