#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""F47 regression suite — the F44 backup mirror gets its own block on the page.

The mirror script (F44) writes its manifest on the **source** side precisely so the
engine can answer „is there a bootable copy of this box, when was it made, is it
proven" without mounting anything. This suite drives the real reader and the real
renderer against synthetic manifests — including the ones that matter most: a run
that stopped happening, a run that failed, and a copy that is incomplete.

  t1   MESHBOX_VERSION minor is the newest feature documented in FEATURES.md
  t2   no manifest and no mirror script -> no block at all (a box without a stick)
  t3   script installed, no manifest -> „installed, never run" (visible, not absent)
  t4   corrupt manifest is treated as „no verdict", never as the last good one
  t5   a full manifest renders age, verdict, cost, coverage, fsck and rsync rows
  t6   age is computed from the epoch stamp, not from the text field
  t7   a run older than MIRROR_STALE_S is reported as STALE in red
  t8   ok=false shows FAILED with the script's own detail, HTML-escaped
  t9   fsck not ok shows the failing return codes in red
  t10  rsync rc 24 (live source) is explained, any other rc means „incomplete copy"
  t11  the manifest's UUIDs, PARTUUIDs and engine hash never reach the page
  t12  the block appears in the published page, and only when there is something to say
  t13  box-config can relocate the manifest and the script path
  t14  durations are humanised, not raw seconds
  t15  CI runs this suite
  t16  no site addressing in the F47 code or in this suite (public repo, F41 rule)

Run:  python3 test-f47.py [engine-path]
"""
import importlib.util
import json
import os
import re
import shutil
import sys
import tempfile
from datetime import datetime, timezone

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


def load_engine(path):
    spec = importlib.util.spec_from_file_location("mn_" + os.path.basename(path), path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


ROOT = os.path.dirname(HERE)
ENGINE = sys.argv[1] if len(sys.argv) > 1 else _find("mesh-neighbors.py")
FEATURES = os.path.join(ROOT, "FEATURES.md")
mn = load_engine(ENGINE)
NOW = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)

td = tempfile.mkdtemp(prefix="f47-")
mn.HTML_OUT = os.path.join(td, "neighbors.html")
mn.GIT_REV_FILE = os.path.join(td, "git-rev.txt")
with open(mn.GIT_REV_FILE, "w", encoding="utf-8") as f:
    f.write("abc1234" + "0" * 33)


def manifest(**over):
    """A manifest as meshbox-mirror.sh really writes it (schema 1, run 2026-12-06)."""
    doc = {
        "schema": 1,
        "epoch": int(NOW.timestamp()) - 3600,
        "utc": "2026-12-06T11:00:00Z",
        "ok": True,
        "detail": "mirror run, rsync boot1=0 root1=0 boot2=0 root2=0, fsck root=0 boot=0",
        "durations_s": {"boot1": 1, "boot2": 1, "root1": 64, "root2": 73, "total": 170},
        "rsync": {"ok": True, "passes": ["boot1=0", "root1=0", "boot2=0", "root2=0"]},
        "fsck": {"ok": True, "root_rc": 0, "boot_rc": 0},
        "source": {"kernel": "6.18.60+rpt-rpi-v8", "engine_md5": "0123456789abcdef0123456789abcdef",
                   "root_uuid": "deadbeef-1111-2222-3333-444444444444",
                   "box_config_sha256": "aabbccddeeff00112233445566778899",
                   "root_used_bytes": 5740355584, "packages_installed": 611},
        "target": {"disk": "/dev/sdb", "boot_dev": "/dev/sdb1", "root_dev": "/dev/sdb2",
                   "boot_partuuid": "12ab34cd-01", "root_partuuid": "12ab34cd-02",
                   "root_uuid": "11111111-aaaa-bbbb-cccc-dddddddddddd",
                   "root_bytes": 14955315200},
        "record_dir": "/var/backups/meshbox-mirror",
    }
    doc.update(over)
    return doc


# t1: the F45 policy is "minor == F-number of the newest feature" — checked against the
# feature log instead of a pin, so the suite does not break at the next feature.
feats = [int(x) for x in re.findall(r"^## F(\d+) ·", open(FEATURES, encoding="utf-8").read(), re.M)]
check("t1 version minor is the newest documented feature",
      re.fullmatch(r"\d+\.\d+\.\d+", mn.MESHBOX_VERSION)
      and int(mn.MESHBOX_VERSION.split(".")[1]) == max(feats) == 49,
      f"{mn.MESHBOX_VERSION} vs features {max(feats)}")

# t2: nothing installed, nothing to say -> None (a box without a target stick)
missing = os.path.join(td, "nope.json")
marker = os.path.join(td, "no-such-script.sh")
check("t2 no manifest and no script gives no block",
      mn.load_mirror_manifest(path=missing, marker=marker) is None, "")

# t3: script installed but never run — the state that has to be visible
open(marker, "w").close()
st = mn.load_mirror_manifest(path=missing, marker=marker)
check("t3 installed-but-never-run is reported, not hidden",
      isinstance(st, dict) and st.get("never_run") is True, str(st))
html = mn.render_mirror_html(st, NOW)
check("t3 never-run renders in red with a plain reason",
      "installed, never run" in html and 'color:#c33' in html, html)

# t4: a corrupt manifest must not be mistaken for a verdict
broken = os.path.join(td, "broken.json")
with open(broken, "w", encoding="utf-8") as f:
    f.write('{"schema": 1, "epo')
check("t4 a truncated manifest falls back to never_run (marker present)",
      mn.load_mirror_manifest(path=broken, marker=marker) == {"never_run": True}, "")
with open(broken, "w", encoding="utf-8") as f:
    json.dump([1, 2, 3], f)
check("t4 a manifest of the wrong shape is never rendered as a verdict",
      mn.load_mirror_manifest(path=broken, marker=marker) == {"never_run": True}
      and mn.load_mirror_manifest(path=broken, marker=os.path.join(td, "gone.sh")) is None, "")

# t5: the whole row set for a good run
html = mn.render_mirror_html(manifest(), NOW)
for row in ("Last run", "Verdict", "Duration of that run", "Copied", "Mirror volume",
            "File systems after umount", "rsync passes", "Reconstruction record"):
    check(f"t5 the manifest row „{row}“ is rendered", f"<th>{row}</th>" in html, html[:400])
check("t5 a good run says what it proved",
      "copy complete, both file systems clean, boot chain present" in html, html[:400])
check("t5 the copied amount and the package count come through",
      "5.3 GiB from the running system" in html and "611 packages recorded" in html, html)

# t6: age from the epoch stamp
check("t6 the age of the run is computed, not copied from the manifest text",
      "(1 h 00 m ago)" in html, html)

# t7: the quiet failure — the timer stopped
stale = manifest(epoch=int(NOW.timestamp()) - 12 * 86400)
html = mn.render_mirror_html(stale, NOW)
check("t7 a 12-day-old mirror is called STALE in red",
      'color:#c33' in html and "STALE: no mirror run for 12 d 00 h" in html, html[:400])
check("t7 a run inside the stale window is not called stale",
      "STALE" not in mn.render_mirror_html(manifest(), NOW), "")
check("t7 the stale window is a week plus jitter headroom",
      mn.MIRROR_STALE_S == 8 * 24 * 3600, str(mn.MIRROR_STALE_S))

# t8: a failed run keeps the script's own reason, escaped
bad = manifest(ok=False, detail='mount failed <script>alert(1)</script>')
html = mn.render_mirror_html(bad, NOW)
check("t8 a failed run says FAILED with the recorded detail",
      ">FAILED<" in html and "mount failed" in html, html[:400])
check("t8 the detail is HTML-escaped, not injected",
      "<script>alert(1)</script>" not in html and "&lt;script&gt;" in html, html[:400])

# t9: fsck verdict
html = mn.render_mirror_html(manifest(fsck={"ok": False, "root_rc": 4, "boot_rc": 0}), NOW)
check("t9 a failing fsck shows its return codes in red",
      "check failed (root rc=4, boot rc=0)" in html and 'color:#c33' in html, html[:400])

# t10: rsync return codes — 24 is a live source, anything else is a short copy
html = mn.render_mirror_html(manifest(rsync={"ok": True, "passes": ["boot1=0", "root1=24",
                                                                   "boot2=0", "root2=0"]}), NOW)
check("t10 rsync rc 24 is explained as files changing during the scan",
      "root1=24" in html and "changed during scan" in html and ">incomplete copy" not in html,
      html[:500])
html = mn.render_mirror_html(manifest(ok=False, detail="rsync failed",
                                      rsync={"ok": False, "passes": ["boot1=0", "root1=3",
                                                                    "boot2=0", "root2=0"]}), NOW)
check("t10 any other rsync rc is called an incomplete copy",
      "incomplete copy: root1=3" in html and 'color:#c33' in html, html[:500])

# t11: the manifest identifies our media; the page must not
doc = manifest()
html = mn.render_mirror_html(doc, NOW)
leaks = [v for v in (doc["source"]["root_uuid"], doc["target"]["root_uuid"],
                     doc["target"]["boot_partuuid"], doc["target"]["root_partuuid"],
                     doc["source"]["engine_md5"], doc["source"]["box_config_sha256"])
         if v in html]
check("t11 no filesystem ID, PARTUUID or engine hash from the manifest reaches the page",
      not leaks, str(leaks))
check("t11 the block stays usable without them (sizes and dates only)",
      "13.9 GiB" in html and "2026-12-06 11:00:00 UTC" in html, html[:400])

# t12: gating in the published page
mn.write_html(rows=[], now_utc=NOW, nodes_ever={}, mirror_st=manifest(), storages=[])
page = open(mn.HTML_OUT, encoding="utf-8").read()
check("t12 the page carries a Backup mirror block",
      "<h3>Backup mirror</h3>" in page and page.count("<h3>Backup mirror</h3>") == 1,
      str(page.count("<h3>Backup mirror</h3>")))
mn.write_html(rows=[], now_utc=NOW, nodes_ever={}, mirror_st=None, storages=[])
page_off = open(mn.HTML_OUT, encoding="utf-8").read()
check("t12 no box state, no block", "<h3>Backup mirror</h3>" not in page_off, "")
check("t12 the block sits directly after the Storage table it belongs to",
      page.index("<h3>Storage</h3>") < page.index("<h3>Backup mirror</h3>"), "")

# t13: box-config relocation (real import of a staged engine copy)
stage = os.path.join(td, "stage")
os.makedirs(stage)
shutil.copy(ENGINE, os.path.join(stage, "mesh-neighbors.py"))
with open(os.path.join(stage, "box-config.json"), "w", encoding="utf-8") as f:
    json.dump({"mirror_manifest_file": os.path.join(td, "elsewhere.json"),
               "mirror_script": os.path.join(td, "elsewhere.sh")}, f)
m2 = load_engine(os.path.join(stage, "mesh-neighbors.py"))
check("t13 box-config relocates the manifest and the script marker",
      m2.MIRROR_MANIFEST_FILE == os.path.join(td, "elsewhere.json")
      and m2.MIRROR_SCRIPT_FILE == os.path.join(td, "elsewhere.sh"),
      f"{m2.MIRROR_MANIFEST_FILE} / {m2.MIRROR_SCRIPT_FILE}")
with open(m2.MIRROR_MANIFEST_FILE, "w", encoding="utf-8") as f:
    json.dump(manifest(), f)
check("t13 the relocated manifest is the one that gets read",
      m2.load_mirror_manifest() is not None
      and m2.load_mirror_manifest()["durations_s"]["total"] == 170, "")
check("t13 defaults are the paths the F44 script really writes",
      mn.MIRROR_MANIFEST_FILE == "/var/lib/meshcore/mirror-latest.json"
      and mn.MIRROR_SCRIPT_FILE == "/usr/local/bin/meshbox-mirror.sh",
      mn.MIRROR_MANIFEST_FILE)

# t14: durations humanised
html = mn.render_mirror_html(manifest(durations_s={"boot1": 2, "boot2": 1, "root1": 9876,
                                                   "root2": 103, "total": 9982}), NOW)
check("t14 durations render as readable times, with the per-pass breakdown",
      "2 h 46 m (boot1 2 s, boot2 1 s, root1 2 h 44 m, root2 1 m 43 s)" in html, html[:500])

# t15: CI wiring
wf = open(os.path.join(ROOT, ".github", "workflows", "test.yml"), encoding="utf-8").read()
check("t15 CI runs this suite", "test-f47.py" in wf, "")

# t16: privacy (public repo) — same rule as F41 t24
suspect = re.compile(r"\b(192\.168\.|10\.\d|172\.(1[6-9]|2\d|3[01])\.|44\.\d+\.\d+\.\d+)\b")
bad = []
for p in (ENGINE, os.path.join(HERE, "test-f47.py")):
    for n, line in enumerate(open(p, encoding="utf-8").read().splitlines(), 1):
        for hit in suspect.findall(line):
            bad.append(f"{os.path.basename(p)}:{n}: {hit}")
        for mac in re.findall(r"\b(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}\b", line):
            octets = mac.lower().split(":")
            # same allowance as test-f41 t24: locally administered, or the synthetic
            # ESP32 example the F34 comment documents
            if octets[0] == "02" or (octets[:3] == ["44", "1b", "f6"]
                                     and octets[3] == "00" and octets[4] == "00"):
                continue
            bad.append(f"{os.path.basename(p)}:{n}: MAC {mac}")
check("t16 no site addressing in the F47 code or this suite", " | ".join(bad[:6]) == "",
      " | ".join(bad[:6]))

print(f"\nOK test-f47: {len(PASS)} checks")
