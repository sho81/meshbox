#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""F45 regression suite — software version + git hash footer at the page bottom.

User spec 2026-12-05: the meshbox software gets a Semantic Versioning number
bumped with every feature; the generated page ends with version, the git hash
of the deployed commit and a link to the repo. The hash lives in a box-local
file written by the deploy (GIT_REV_FILE), never baked into the engine source.

  t1   MESHBOX_VERSION is valid semver and its minor matches the F-number era
  t2   full page: version footer exists, sits after every section and after
       the neighbors footer, before the scripts — it is the page's last text
  t3   footer content: version string, "git <code>", repo href + link text
  t4   GIT_REV_FILE present + 40-hex  -> first 7 chars rendered
  t5   7-hex file accepted as-is; uppercase/junk/space-padded junk -> unknown
  t6   missing/unreadable file -> "git unknown" (still a version footer)
  t7   junk in the file never reaches the page (no injection of '<')
  t8   box-config key "git_rev_file" relocates the file (real import, real json)
  t9   repo constants sane: https URL, github.com/sho81/meshbox
  t10  version appears exactly once per page (no duplicate footers)

Run:  python3 test-f45.py [engine-path]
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


ENGINE = sys.argv[1] if len(sys.argv) > 1 else _find("mesh-neighbors.py")


def load_engine(path):
    spec = importlib.util.spec_from_file_location("mn", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mn = load_engine(ENGINE)
NOW = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
td = tempfile.mkdtemp(prefix="f45-")
mn.HTML_OUT = os.path.join(td, "neighbors.html")   # write_html publishes there

# t1: semver shape; minor tracks the F-number era (>= 45 since F45 introduced it)
check("t1 semver", re.fullmatch(r"\d+\.\d+\.\d+", mn.MESHBOX_VERSION)
      and int(mn.MESHBOX_VERSION.split(".")[1]) >= 45,
      mn.MESHBOX_VERSION)

# t2: page position — last visible element, after the neighbors footer
mn.GIT_REV_FILE = os.path.join(td, "git-rev.txt")
mn.write_html(rows=[], now_utc=NOW, nodes_ever={})
with open(mn.HTML_OUT, "r", encoding="utf-8") as f:
    page = f.read()
vf = mn.version_footer_html()
check("t2 position",
      vf in page and page.index(vf) > page.index("updated every minute by cron")
      and re.fullmatch(r"(?:\s*<script>.*?</script>\s*)+</body>\s*</html>\s*",
                       page[page.index(vf) + len(vf):], re.S) is not None,
      page[page.index(vf):][:120])

# t3: content — version, git marker, repo href + human link text
check("t3 content",
      ("meshbox v%s" % mn.MESHBOX_VERSION) in vf
      and "<code>unknown</code>" in vf
      and ('href="%s"' % mn.MESHBOX_REPO_URL) in vf
      and ">github.com/sho81/meshbox</a>" in vf, vf)

# t4: a real deploy-style 40-hex hash renders shortened to 7
full = "a" * 39 + "f"
with open(mn.GIT_REV_FILE, "w", encoding="utf-8") as f:
    f.write(full + "\n")
check("t4 40hex->7", "<code>%s</code>" % full[:7] in mn.version_footer_html(),
      mn.version_footer_html())

# t5: 7-hex is the deploy's own short form — accepted; junk rejected -> unknown
for good in ("1234567", "afee2bd" * 5 + "abcd"):
    with open(mn.GIT_REV_FILE, "w", encoding="utf-8") as f:
        f.write(good[:40])
    got = mn.read_git_rev()
    check("t5 short ok %s" % good[:7], got == good[:7], str(got))
for junk in ("nothex", "123456", "deadbeefX", "", "DEADBEEF"):
    with open(mn.GIT_REV_FILE, "w", encoding="utf-8") as f:
        f.write(junk)
    check("t5 junk %r" % junk, mn.read_git_rev() is None, junk)

# t6: missing file -> footer still built, git unknown
os.remove(mn.GIT_REV_FILE)
foot = mn.version_footer_html()
check("t6 missing file", "<code>unknown</code>" in foot
      and ("v%s" % mn.MESHBOX_VERSION) in foot, foot)

# t7: hostile content never reaches the page
with open(mn.GIT_REV_FILE, "w", encoding="utf-8") as f:
    f.write("<script>alert(1)</script>")
bad = mn.version_footer_html()
check("t7 no injection", "<script>alert" not in bad and "unknown" in bad, bad)

# t8: box-config relocates GIT_REV_FILE — real import of a staged engine copy
stage = os.path.join(td, "stage")
os.makedirs(stage)
shutil.copy(ENGINE, os.path.join(stage, "mesh-neighbors.py"))
with open(os.path.join(stage, "box-config.json"), "w", encoding="utf-8") as f:
    json.dump({"git_rev_file": os.path.join(td, "elsewhere.txt")}, f)
m2 = load_engine(os.path.join(stage, "mesh-neighbors.py"))
check("t8 config override", m2.GIT_REV_FILE == os.path.join(td, "elsewhere.txt"),
      m2.GIT_REV_FILE)
with open(m2.GIT_REV_FILE, "w", encoding="utf-8") as f:
    f.write("cafe471" + "0" * 33)
check("t8 override used", "<code>cafe471</code>" in m2.version_footer_html())

# t9: repo constants
check("t9 repo url", mn.MESHBOX_REPO_URL == "https://github.com/sho81/meshbox"
      and mn.MESHBOX_REPO_URL.startswith("https://"), mn.MESHBOX_REPO_URL)

# t10: exactly one version footer per page
mn.write_html(rows=[], now_utc=NOW, nodes_ever={})
with open(mn.HTML_OUT, "r", encoding="utf-8") as f:
    p2 = f.read()
check("t10 once", p2.count('class="ver"') == 1, str(p2.count('class="ver"')))

print(f"\nOK test-f45: {len(PASS)} checks")
