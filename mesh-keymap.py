#!/usr/bin/python3
# SPDX-License-Identifier: MIT
"""mesh-keymap — refresh the F31 node key map from the public MeshCore map.

The dashboard (mesh-neighbors.py) only ever sees each neighbor's 8-hex
public_key prefix; map.meshcore.io opens a node deep link only for the FULL
64-hex public key. This helper downloads the map's public node list and
stores, for every prefix we have ever heard (nodes-ever.json), the full key
in <state-dir>/mesh-keys.json. Nodes that were never published on the map
get no entry and therefore no link — nothing is invented or leaked here.
Since F35 the same run also stores each matched node's advertised name
(adv_name) in <state-dir>/mesh-names-auto.json; the engine uses it as the
lowest-priority label source (mesh-node-names.json and box-config
node_names still win).

The API has no partial query: prefix params are ignored server-side and
/nodes/<prefix> is a 400, so the full list is the minimum work. It is served
gzipped (~19 MB transfer; ~57 MB raw) — that is why the dashboard button
carries a confirm warning and the service enforces a 15 min cooldown. The
reply is streamed and parsed object-by-object (raw_decode), so peak memory
stays low even on a 1 GB Pi; only matching keys are kept.

F33: the complete reply is kept as a gzipped snapshot, not just the handful
of matched keys: <state-dir>/keymap-snapshot-YYYYMMDD-HHMM.json.gz. The raw
bytes are teed to a ".part" file while parsing; the snapshot goes live only
after the whole run validated — HTTP 200, gzip decompressed to EOF (a
truncated 19 MB stream would otherwise look fine mid-flight) and at least
one node parsed. A failed run never touches existing snapshots or keys.
After a successful swap the two newest snapshots are kept (rollback copy),
older ones are pruned.

After every run it writes <state-dir>/keymap-status.json:
    {"last_run": "YYYY-MM-DD HH:MM UTC", "result": "OK|SKIPPED|FAIL",
     "detail": "1234 nodes scanned, 20 keys stored, 18.2 MB transfer",
     "file_bytes": 1394, "snapshot": "keymap-snapshot-...json.gz",
     "snapshot_bytes": 19223347}
which the dashboard renders as "Last node lookup: ... — OK (...)".

Usage:
    mesh-keymap.py [--state-dir DIR]            # do a lookup run
    mesh-keymap.py --status-only RESULT [--detail TEXT]   # just log a status
Stdlib only. Run manually, or from the time-sync service via the dashboard
button (see mesh-time-sync.py /keymap-update).
"""
import argparse
import gzip
import json
import os
import sys
import time
import urllib.request

MAP_URL = "https://map.meshcore.io/api/v1/nodes"
DEFAULT_STATE_DIR = "/var/lib/meshcore"
KEYS_FILE = "mesh-keys.json"
AUTO_NAMES_FILE = "mesh-names-auto.json"          # F35 adv_name map
STATUS_FILE = "keymap-status.json"
NODES_EVER_FILE = "nodes-ever.json"
SNAPSHOT_PREFIX = "keymap-snapshot-"          # F33 dated snapshots
SNAPSHOT_SUFFIX = ".json.gz"
SNAPSHOT_KEEP = 2
UA = "meshbox-keymap/1.0 (+local dashboard key refresh)"


def log(msg):
    print(time.strftime("%Y-%m-%d %H:%M:%S UTC ") + msg)


def write_json_atomic(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=1, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)


def write_status(state_dir, result, detail, started, extra=None):
    st = {"last_run": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(started)),
          "result": result, "detail": detail}
    if extra:
        st.update(extra)
    try:
        write_json_atomic(os.path.join(state_dir, STATUS_FILE), st)
    except OSError as e:
        log(f"status write failed: {e}")


def wanted_prefixes(state_dir):
    """8-hex prefixes seen so far (upper); empty set without usable state."""
    try:
        with open(os.path.join(state_dir, NODES_EVER_FILE), "r",
                  encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return {str(k).upper()[:8] for k in data}
    except (OSError, ValueError) as e:
        log(f"warning: cannot read nodes-ever state: {e}")
    return set()


def iter_objects(stream, decoder):
    """Yield the objects of one JSON array, incrementally (bounded memory).

    stream yields decompressed bytes; raw_decode handles nested objects and
    braces inside strings, incomplete objects just buffer more input.
    """
    buf = b""
    while True:
        start = buf.find(b"{")
        if start != -1:
            try:
                obj, end = decoder.raw_decode(buf[start:].decode("utf-8", "replace"))
            except ValueError:
                pass                            # incomplete object: buffer more
            else:
                yield obj
                buf = buf[start + end:]
                continue
        chunk = stream.read(65536)
        if not chunk:
            return
        if start != -1:
            buf = buf[start:]                   # drop the separator/whitespace junk
        buf += chunk


class _Tee:
    """Pass-through reader recording every byte it serves into a sink file."""

    def __init__(self, src, sink):
        self.src, self.sink = src, sink
        self.count = 0

    def read(self, n=-1):
        chunk = self.src.read(n)
        if chunk:
            self.sink.write(chunk)
            self.count += len(chunk)
        return chunk


def fetch_and_tee(state_dir, tmp_path):
    """Stream the public node list into tmp_path; parse while doing so.

    Returns (hits, auto_names, scanned, xfer_bytes). Raises on any integrity
    doubt: non-gzip-clean stream (BadGzipFile/OSError at EOF) or zero nodes —
    the caller then discards tmp_path and keeps every previous file untouched.
    The snapshot is always gzipped: an uncompressed reply gets compressed
    on the way in.
    """
    want = wanted_prefixes(state_dir)
    req = urllib.request.Request(MAP_URL, headers={
        "Accept-Encoding": "gzip", "User-Agent": UA})
    hits, auto_names, scanned = {}, {}, 0
    decoder = json.JSONDecoder()
    with urllib.request.urlopen(req, timeout=60) as resp, \
            open(tmp_path, "wb") as tmpf:
        gzipped = (resp.headers.get("Content-Encoding") or "").lower() == "gzip"
        sink = tmpf
        gz_wrap = None
        if not gzipped:                     # store snapshots uniformly gzip-compressed
            gz_wrap = gzip.GzipFile(fileobj=tmpf, mode="wb")
            sink = gz_wrap
        tee = _Tee(resp, sink)
        raw = gzip.GzipFile(fileobj=tee) if gzipped else tee
        for node in iter_objects(raw, decoder):
            scanned += 1
            if not isinstance(node, dict):
                continue
            pk = node.get("public_key")
            pref = pk[:8].upper() if isinstance(pk, str) and len(pk) == 64 else None
            if pref and (not want or pref in want):
                hits[pref] = pk.lower()
                name = node.get("adv_name")         # F35: advertised name too
                if isinstance(name, str) and name.strip():
                    auto_names[pref] = name.strip()
        if gz_wrap is not None:
            gz_wrap.close()                 # gzip trailer; errors would surface here
        if scanned < 1:
            raise ValueError("reply parsed but contained no nodes")
    return hits, auto_names, scanned, tee.count


def snapshot_name(started):
    return f"{SNAPSHOT_PREFIX}{time.strftime('%Y%m%d-%H%M', time.gmtime(started))}{SNAPSHOT_SUFFIX}"


def prune_snapshots(state_dir):
    """Keep the SNAPSHOT_KEEP newest dated snapshots, drop the rest."""
    try:
        names = sorted(n for n in os.listdir(state_dir)
                       if n.startswith(SNAPSHOT_PREFIX) and n.endswith(SNAPSHOT_SUFFIX))
        for old in names[:-SNAPSHOT_KEEP]:
            try:
                os.remove(os.path.join(state_dir, old))
            except OSError:
                pass
    except OSError:
        pass


def merge_existing(state_dir, new_hits, file_name=KEYS_FILE, lower_values=True):
    """Merge new hits over the stored map (new entries win); F35 reuses this
    for the adv_name map (lower_values=False, names are shown verbatim)."""
    path = os.path.join(state_dir, file_name)
    try:
        with open(path, "r", encoding="utf-8") as f:
            old = json.load(f)
        if isinstance(old, dict):
            merged = {str(k).upper(): (str(v).lower() if lower_values else str(v))
                      for k, v in old.items()}
            merged.update(new_hits)
            return merged
    except (OSError, ValueError):
        pass
    return dict(new_hits)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--state-dir", default=DEFAULT_STATE_DIR)
    ap.add_argument("--status-only", metavar="RESULT",
                    help="only write keymap-status.json (RESULT: OK/SKIPPED/FAIL)")
    ap.add_argument("--detail", default="")
    args = ap.parse_args()
    started = time.time()
    os.makedirs(args.state_dir, exist_ok=True)

    if args.status_only:
        write_status(args.state_dir, args.status_only.upper(),
                     args.detail or "no detail", started)
        return 0

    snap = os.path.join(args.state_dir, snapshot_name(started))
    tmp = snap + ".part"
    try:
        try:
            hits, auto_names, scanned, xfer = fetch_and_tee(args.state_dir, tmp)
            os.replace(tmp, snap)           # validated -> snapshot goes live
        except BaseException:
            try:
                os.remove(tmp)              # never leave a half snapshot behind
            except OSError:
                pass
            raise
        prune_snapshots(args.state_dir)
        merged = merge_existing(args.state_dir, hits)
        out = os.path.join(args.state_dir, KEYS_FILE)
        write_json_atomic(out, merged)
        merged_names = merge_existing(args.state_dir, auto_names,
                                      file_name=AUTO_NAMES_FILE, lower_values=False)
        write_json_atomic(os.path.join(args.state_dir, AUTO_NAMES_FILE), merged_names)
        size = os.path.getsize(out)
        snap_bytes = os.path.getsize(snap)
        detail = (f"{scanned} nodes scanned, {len(merged)} keys stored, "
                  f"{len(merged_names)} names stored, "
                  f"{xfer / 1e6:.1f} MB transfer, file {size / 1024:.1f} KB, "
                  f"snapshot {snap_bytes / 1e6:.1f} MB")
        write_status(args.state_dir, "OK", detail, started,
                     extra={"file_bytes": size, "snapshot": os.path.basename(snap),
                            "snapshot_bytes": snap_bytes})
        log("OK: " + detail)
        return 0
    except Exception as e:                       # noqa: BLE001 - report, never crash silently
        detail = f"{type(e).__name__}: {e}"
        write_status(args.state_dir, "FAIL", detail, started)
        log("FAIL: " + detail)
        return 1


if __name__ == "__main__":
    sys.exit(main())
