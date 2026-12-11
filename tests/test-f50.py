#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""F50 checks — public page vs. mTLS admin area.

The split F50 introduces is worth testing on four independent levels, because a
mistake in any one of them silently reopens a write door:

  1. the DEPLOYED WEB CONFIGS: the public server (:80) must carry no route to a
     write service at all; the admin server (:8443) must demand a client
     certificate and hand its DN to the backend;
  2. the PAGE RENDER: one engine run publishes two areas — the public page must
     not even NAME a write endpoint (no button, no JS target), the admin page
     must carry all of them;
  3. the mTLS MECHANISM itself, reproduced with the python stdlib: a listener
     that requires a client certificate really refuses a connection without one,
     refuses a foreign CA, and lets the verified identity reach the backend —
     so "404 on :80 + refusal on :8443" is a measured property, not an
     assumption about nginx;
  4. the PKI helper: CA, box certificate, client certificate, revocation and
     CRL must work as a chain, and no secret may ever travel in argv.

Plus the standing hygiene scan: no key or certificate material in the repo, and
no device address in the F50 artifacts.

Covers:
  t1..t4   public nginx artifact: no 'location = /<write>' left (all four)
  t5       public nginx artifact still serves the page on :80
  t6..t12  admin nginx artifact: :8443 + TLS, client certificate mandatory, our
           CA + CRL, X-Admin-DN on every write route, all four endpoints, only
           loopback backends, serves the admin page variant
  t13      admin http-level artifact (log_format + limit_conn_zone)
  t14,t15  lighttpd artifact: page stays, write routes gone, :8443 warning
  t16,t17  one run publishes BOTH areas; admin path follows HTML_OUT
  t18..t21 public page never names a write endpoint (all four words)
  t22      public page has no button and no fetch() at all
  t23      admin page carries buttons and JS for every write endpoint
  t24,t25  both areas state which area they are; no marker text survives
  t26,t27  split_admin_areas is subtraction only (byte-identical outside)
  t28      the apt-probe button is admin-only where its file exists
  t29,t30  PAGE_MODE admin/public single-variant modes (test-harness knob)
  t31..t34 stdlib mTLS: no certificate => refused; foreign CA => refused;
           our certificate => served, and the caller is identified by the
           subject that was verified
  t35,t36 both write services put that identity into their access line, and
           stay unchanged for loopback self-tests (admin=local)
  t37..t46 meshbox-pki.sh: bash -n, no secret in argv, 395-day leaves, CA,
           box certificate, client certificate + PKCS#12, clientAuth EKU,
           revoke by serial, CRL content, revoked certificate fails verify,
           a repeated device password aborts before anything is signed
  t47,t48  repo hygiene: no key/certificate material, no device address
  t49      the F50 artifacts explain both boxes without naming a machine
  t50      FEATURES.md documents F50
  t51      every public artifact refuses the admin artifact by name, and the admin
           artifact really serves it
  t52      the drill measures that refusal and fetches the real page URL
           (meshbox.html, not the doc root)
  t53      the engine names the two areas meshbox.html / meshbox-admin.html
  t54,t55  both public listeners redirect the doc root to the public page, and the
           redirect target is exactly what the engine publishes
  t57,t58  F54: the admin vHost pins ssl_protocols to TLSv1.3 (one directive, no
           older version), and the drill measures the floor on the wire

Run:  python3 test-f50.py [engine-path]
"""
import atexit
import datetime
import importlib  # noqa: F401  (kept out of the way of the exec'd engine)
import os
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import types
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
ENGINE = sys.argv[1] if len(sys.argv) > 1 else os.path.join(REPO, "mesh-neighbors.py")
DEPLOY = os.path.join(REPO, "deploy")
FEATURES = os.path.join(REPO, "FEATURES.md")

failures = 0
count = 0


def check(name, ok, info=""):
    global count, failures
    count += 1
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else " :: " + str(info)[:400]))
    if not ok:
        failures += 1


WRITE_WORDS = ("settime", "keymap-update", "wlan-scan", "apt-probe")
HAVE_OSSL = shutil.which("openssl") is not None

# F51: the two page areas are named here once. The engine must agree (t53), and
# every serving artifact is checked against these names — so a rename in the
# engine without the nginx/lighttpd rules going red is caught, and vice versa.
PUBLIC_PAGE = "meshbox.html"
ADMIN_PAGE = "meshbox-admin.html"

nginx_public = open(os.path.join(DEPLOY, "nginx-sites-enabled-default.conf"),
                    encoding="utf-8").read()
nginx_admin = open(os.path.join(DEPLOY, "nginx-mesh-admin.conf"), encoding="utf-8").read()
nginx_http = open(os.path.join(DEPLOY, "nginx-mesh-admin-http.conf"),
                  encoding="utf-8").read()
lighttpd = open(os.path.join(DEPLOY, "lighttpd-mesh-dashboard.conf"),
                encoding="utf-8").read()
pki_sh = open(os.path.join(DEPLOY, "meshbox-pki.sh"), encoding="utf-8").read()

# ------------------------------------------------- 1. deployed config shape --
for i, word in enumerate(WRITE_WORDS):
    check("t%d public nginx artifact has no 'location = /%s'" % (1 + i, word),
          ("location = /" + word) not in nginx_public,
          [ln for ln in nginx_public.splitlines() if word in ln][:3])

check("t5 public nginx artifact still serves the page on :80",
      "listen 80 default_server" in nginx_public)

check("t6 admin nginx artifact listens on :8443 with TLS",
      "listen 8443 ssl" in nginx_admin and "listen [::]:8443 ssl" in nginx_admin)
check("t7 admin nginx artifact makes a client certificate mandatory",
      re.search(r"ssl_verify_client\s+on", nginx_admin) is not None)
check("t8 admin nginx artifact trusts our own CA and checks the CRL",
      re.search(r"ssl_client_certificate\s+/etc/meshbox/pki/ca\.crt", nginx_admin) is not None
      and re.search(r"ssl_crl\s+/etc/meshbox/pki/ca\.crl", nginx_admin) is not None)
check("t9 admin artifact hands the verified DN and serial to every write route",
      nginx_admin.count("proxy_set_header X-Admin-DN $ssl_client_s_dn") == 4
      and nginx_admin.count("proxy_set_header X-Admin-Serial $ssl_client_serial") == 4,
      (nginx_admin.count("X-Admin-DN"), nginx_admin.count("X-Admin-Serial")))
check("t10 admin artifact proxies all four write endpoints",
      all(("location = /" + w) in nginx_admin for w in WRITE_WORDS),
      [w for w in WRITE_WORDS if ("location = /" + w) not in nginx_admin])
check("t11 admin artifact proxies only to the loopback services",
      "http://127.0.0.1:8090" in nginx_admin and "http://127.0.0.1:8091" in nginx_admin
      and not re.search(r"proxy_pass\s+https?://(?!127\.0\.0\.1)", nginx_admin))
check("t12 admin artifact serves the admin variant of the page",
      ADMIN_PAGE in nginx_admin and "try_files /" + ADMIN_PAGE in nginx_admin)
check("t13 admin http-level artifact defines the log format and the conn zone",
      "log_format meshadmin" in nginx_http and "limit_conn_zone" in nginx_http
      and "$ssl_client_s_dn" in nginx_http)
check("t14 lighttpd artifact keeps the page but loses every write route",
      'alias.url += ( "/mesh" => "/var/www/mesh" )' in lighttpd
      and "proxy.server" not in lighttpd
      and not re.search(r'\$HTTP\["url"\]\s*=~\s*\^/\(settime', lighttpd),
      [ln for ln in lighttpd.splitlines()
       if "proxy" in ln and not ln.lstrip().startswith("#")][:3])
check("t15 lighttpd artifact warns about the skyaware :8443 example",
      "89-skyaware" in lighttpd and "8443" in lighttpd)

# --------------------------------------------------- 2. engine: two areas ----
src = open(ENGINE, encoding="utf-8").read()
mod = types.ModuleType("engine")
mod.__file__ = ENGINE
exec(compile(src, ENGINE, "exec"), mod.__dict__)

# engine default output, captured before the harness redirects HTML_OUT below
eng_default_out = mod.HTML_OUT

tmp = tempfile.mkdtemp(prefix="f50-render-")
# every temporary directory is registered with atexit: a red run must not leave
# rendered pages, test keys or archives behind in /tmp
atexit.register(lambda: shutil.rmtree(tmp, ignore_errors=True))
mod.HTML_OUT = os.path.join(tmp, "neighbors.html")
mod.names = {}
now = datetime.datetime(2026, 12, 8, 12, 0, tzinfo=datetime.timezone.utc)
rows = [("ABCDEF01", 0, -168)]
ever = {"ABCDEF01": {"last": "2026-12-08 11:59:00 UTC",
                     "best_db": -42.0, "worst_db": -55.0, "sightings": 3}}
# The three write sections that need data are switched on, so the render really
# does contain the buttons this test then looks for.
mod.write_html(rows, now, nodes_ever=ever,
               ntp={"synced": "yes", "ntp": "active", "tz": "UTC"},
               nets={"eth0": {"ip": "10.0.0.1/24", "state": "up"}},
               # the WLAN button only exists where a working interface exists (F49)
               wifi_iface="wlan0", wlan_scan={"iface": "wlan0", "ssids": [],
                                              "scanned_utc": "2026-12-08 11:58:00 UTC"},
               apt_st={"host": "deb.example", "port": 3142, "reachable": True,
                       "selected": "deb.example:3142", "age_s": 120})

pub_p, adm_p = mod.HTML_OUT, mod.admin_out_path()
check("t16 one run publishes BOTH page areas",
      os.path.isfile(pub_p) and os.path.isfile(adm_p), (pub_p, adm_p))
check("t17 the admin page is the sibling of a redirected HTML_OUT",
      os.path.dirname(adm_p) == tmp
      and os.path.basename(adm_p) == ADMIN_PAGE, adm_p)

pub = open(pub_p, encoding="utf-8").read()
adm = open(adm_p, encoding="utf-8").read()

for i, w in enumerate(WRITE_WORDS):
    check("t%d public page never mentions the write endpoint /%s" % (18 + i, w),
          w not in pub, [ln for ln in pub.splitlines() if w in ln][:2])

check("t22 public page has no button and no fetch() call at all",
      "<button" not in pub and "fetch(" not in pub,
      [ln for ln in pub.splitlines() if "<button" in ln or "fetch(" in ln][:2])
check("t23 admin page carries button and JS for every write endpoint that renders here",
      all(("fetch('/" + w + "'") in adm
          for w in ("settime", "keymap-update", "wlan-scan"))
      and adm.count('class="tbtn"') >= 3,
      [w for w in WRITE_WORDS if ("fetch('/" + w + "'") not in adm])
check("t24 both areas state which one they are (badge only in admin)",
      '<body data-area="public">' in pub and '<body data-area="admin">' in adm
      and '<span class="area-badge">admin area</span>' in adm
      and '<span class="area-badge area-public">public area</span>' in pub
      and 'class="area-badge area-public"' not in adm)

# F51: each area links to its sibling. The public page cannot know which address
# the visitor typed (LAN or Hamnet), so its link is filled in by AREA_JS from
# location.hostname; the admin page links back by name, same doc root.
check("t24b public page links to the admin area without naming a write endpoint",
      'id="area-link"' in pub and "AREA_JS" not in pub
      and "location.hostname" in pub and "8443" in pub
      and not any(("fetch('/" + w + "'") in pub for w in WRITE_WORDS), pub[:200])
check("t24c admin page links back to the public page",
      'href="/' + PUBLIC_PAGE + '"' in adm)
check("t25 no marker text survives in either page",
      "F50-ADMIN" not in pub and "F50-ADMIN" not in adm)

# The split must be subtraction only — that is what makes t18..t21 a statement
# about the whole page and not about one section. Checked at its source: on a
# marked-up sample, deleting the admin payloads from the admin variant has to
# leave exactly the public variant.
admin_bits = ['<button>tbtn</button><script>fetch("/settime")</script>',
              '<button id="apt-probe-btn">go</button>']
sample = ('<html><body><p>shared</p>'
          + mod.admin_only(admin_bits[0])
          + '<p>shared-2</p>'
          + mod.admin_only(admin_bits[1])
          + '<p>shared-3</body></html>')
p_pub, p_adm = mod.split_admin_areas(sample)
# F51: the one allowed difference besides the marked regions is the area line
# (badge + sibling link), which split_admin_areas inserts in both variants.
AREA_LINE = re.compile(r'\n<div class="area-line">.*?</div>', re.S)
stripped = p_adm.replace('<body data-area="admin">', "<body>", 1)
stripped = AREA_LINE.sub("", stripped, count=1)
for bit in admin_bits:
    stripped = stripped.replace(bit, "", 1)
other = p_pub.replace('<body data-area="public">', "<body>", 1)
other = AREA_LINE.sub("", other, count=1)
check("t26 outside the marked regions and the area line, both variants are "
      "byte-identical", stripped == other, (p_pub, stripped))
check("t27 the marked regions really drop out of the public page",
      "/settime" in p_adm and "/settime" not in p_pub
      and "apt-probe-btn" not in p_pub and "shared-2" in p_pub and "shared-3" in p_pub)

# apt-probe button: rendered only where the box has the F41 candidate file, and
# then inside an admin region. The default candidate path belongs to the box, so
# the file is passed in — that is also what t23 could not cover in a fixture.
cand = os.path.join(tmp, "apt-candidates.json")
open(cand, "w").write('{"candidates": []}')
apt_html = mod.render_apt_source_html({"host": "deb.example", "port": 3142,
                                       "reachable": True}, now, candidates_file=cand)
apt_pub, apt_adm = mod.split_admin_areas("<body>" + apt_html + "</body>")
check("t28 the apt-probe button+JS are admin-only, the source table stays public",
      mod.ADMIN_START in apt_html and "apt-probe-btn" in apt_html
      and "apt-probe-btn" in apt_adm and "fetch('/apt-probe'" in apt_adm
      and "apt-probe" not in apt_pub,
      (apt_html[:200], apt_pub[:200]))

# PAGE_MODE knobs (each in its own directory: "admin"/"public" must write exactly
# one file, and a leftover from the "both" run above must not be mistaken for one)
for mode, want_fetch in (("admin", True), ("public", False)):
    onedir = tempfile.mkdtemp(prefix="f50-mode-")
    atexit.register(lambda d=onedir: shutil.rmtree(d, ignore_errors=True))
    mod.PAGE_MODE = mode
    mod.HTML_OUT = os.path.join(onedir, "neighbors.html")
    mod.write_html(rows, now, nodes_ever=ever, ntp={"synced": "yes", "ntp": "active"})
    page = open(mod.HTML_OUT, encoding="utf-8").read()
    files = sorted(os.listdir(onedir))
    has_write_js = "fetch('/settime'" in page
    check("t%d PAGE_MODE=%s publishes exactly this one variant"
          % (29 + (mode == "public"), mode),
          has_write_js == want_fetch and ('data-area="%s"' % mode) in page
          and files == ["neighbors.html"], (files, has_write_js))
    shutil.rmtree(onedir, ignore_errors=True)

# ------------------------------- 3. mTLS mechanism, stdlib reproduction -----
TLS_CHECKS = ("t31 handshake WITHOUT a client certificate is refused (no request)",
              "t32 certificate of a FOREIGN CA is refused",
              "t33 valid client certificate => request is served",
              "t34 the caller is identified by the certificate subject")

if not HAVE_OSSL:
    for name in TLS_CHECKS:
        check(name + " (skipped: no openssl)", True)
else:
    tls = tempfile.mkdtemp(prefix="f50-tls-")
    # Test keys and certificates live in a temporary directory: they are removed
    # even when a check raises, so a red run cannot leave key material behind.
    atexit.register(lambda d=tls: shutil.rmtree(d, ignore_errors=True))

    def ossl(*args):
        return subprocess.run(("openssl",) + args, cwd=tls, capture_output=True,
                              text=True, check=True)

    def leaf(who, cn, ext, ca="ca"):
        ossl("genpkey", "-algorithm", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
             "-out", who + ".key")
        ossl("req", "-new", "-key", who + ".key", "-subj", "/CN=" + cn, "-out", who + ".csr")
        ossl("x509", "-req", "-in", who + ".csr", "-CA", ca + ".crt", "-CAkey", ca + ".key",
             "-CAcreateserial", "-days", "5", "-extfile", ext, "-out", who + ".crt")

    ossl("genpkey", "-algorithm", "ed25519", "-out", "ca.key")
    ossl("req", "-x509", "-new", "-key", "ca.key", "-days", "5",
         "-subj", "/CN=f50 test CA", "-out", "ca.crt")
    open(os.path.join(tls, "srv.ext"), "w").write(
        "subjectAltName=IP:127.0.0.1\nextendedKeyUsage=serverAuth\n")
    open(os.path.join(tls, "cli.ext"), "w").write("extendedKeyUsage=clientAuth\n")
    leaf("srv", "meshbox-admin", "srv.ext")
    leaf("good", "maint-pc f50-good", "cli.ext")

    # second CA, to prove "any certificate" is not enough
    ossl("genpkey", "-algorithm", "ed25519", "-out", "evil-ca.key")
    ossl("req", "-x509", "-new", "-key", "evil-ca.key", "-days", "5",
         "-subj", "/CN=foreign CA", "-out", "evil-ca.crt")
    leaf("evil", "forged", "cli.ext", ca="evil-ca")

    seen = {}

    class Secured(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            # nginx hands the verified client certificate on as X-Admin-DN; here
            # the identity is read from the TLS handshake itself, which proves the
            # point F50 relies on: WHO may write comes from the certificate, not
            # from anything the client puts in a header.
            cert = self.connection.getpeercert()
            subject = cert.get("subject") or ()
            seen["dn"] = ",".join("=".join(p) for r in subject for p in r)
            seen["issuer"] = ",".join("=".join(p)
                                      for r in (cert.get("issuer") or ()) for p in r)
            self.send_response(202)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(os.path.join(tls, "srv.crt"), os.path.join(tls, "srv.key"))
    ctx.load_verify_locations(os.path.join(tls, "ca.crt"))
    ctx.verify_mode = ssl.CERT_REQUIRED          # the ssl_verify_client on analogue
    srv = HTTPServer(("127.0.0.1", 0), Secured)
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def call(client_files=None):
        import http.client
        ctxc = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctxc.load_verify_locations(os.path.join(tls, "ca.crt"))
        if client_files:
            ctxc.load_cert_chain(*client_files)
        conn = http.client.HTTPSConnection("127.0.0.1", port, context=ctxc, timeout=10)
        try:
            conn.request("POST", "/settime", body=b"{}", headers={"Content-Length": "2"})
            r = conn.getresponse()
            return r.status, r.read()
        finally:
            conn.close()

    refused_no = ""
    try:
        call()
        refused_no = "request went through"
    except (ssl.SSLError, OSError) as e:
        refused_no = str(e)
    check(TLS_CHECKS[0], bool(refused_no) and refused_no != "request went through",
          refused_no)

    refused_bad = False
    try:
        call((os.path.join(tls, "evil.crt"), os.path.join(tls, "evil.key")))
    except (ssl.SSLError, OSError):
        refused_bad = True
    check(TLS_CHECKS[1], refused_bad)

    status, body = 0, b""
    try:
        status, body = call((os.path.join(tls, "good.crt"), os.path.join(tls, "good.key")))
    except Exception as e:                          # noqa: BLE001 - shown in the failure
        body = str(e).encode()
    check(TLS_CHECKS[2], status == 202, body)
    check(TLS_CHECKS[3], "f50-good" in seen.get("dn", ""), seen)
    srv.shutdown()
    srv.server_close()
    shutil.rmtree(tls, ignore_errors=True)

# --------------- the write services audit WHO acted (X-Admin-DN) -------------
def load_service(fname):
    path = os.path.join(REPO, fname)
    m = types.ModuleType(os.path.basename(fname).replace("-", "_")[:-3])
    m.__file__ = path
    exec(compile(open(path, encoding="utf-8").read(), path, "exec"), m.__dict__)
    return m


class Headers:
    def __init__(self, d):
        self.d = d

    def get(self, key, default=None):
        return self.d.get(key, default)


class FakeRequest:
    pass


for fname, label in (("mesh-time-sync.py", "t35 time-sync service"),
                     ("deploy/meshbox-apt-probe.py", "t36 apt-probe service")):
    svc = load_service(fname)
    with_id, local = FakeRequest(), FakeRequest()
    with_id.headers = Headers({"X-Admin-DN": "CN=maint-pc 2027",
                               "X-Admin-Serial": "1001"})
    local.headers = Headers({})
    check("%s names the verified identity in its access line" % label,
          svc.Handler._admin_id(with_id) == 'admin="CN=maint-pc 2027" serial=1001'
          and svc.Handler._admin_id(local) == "admin=local",
          (svc.Handler._admin_id(with_id), svc.Handler._admin_id(local)))

# ------------------------------------------------------- 4. the PKI helper ---
pki = os.path.join(DEPLOY, "meshbox-pki.sh")
check("t37 meshbox-pki.sh passes bash -n",
      subprocess.run(("bash", "-n", pki), capture_output=True, text=True).returncode == 0)
check("t38 meshbox-pki.sh never puts a secret in argv",
      "-pass pass:" not in pki_sh and "-passout pass:" not in pki_sh
      and "-passin pass:" not in pki_sh and "-password" not in pki_sh,
      [ln for ln in pki_sh.splitlines()
       if "pass:" in ln and not ln.lstrip().startswith("#")][:3])
check("t39 meshbox-pki.sh keeps leaf certificates at one year",
      re.search(r"^DAYS_LEAF=395\b", pki_sh, re.M) is not None)

PKI_CHECKS = ("t40 pki ca-init creates a CA",
              "t41 pki signs a box certificate carrying the addresses it is reached by",
              "t42 pki signs a client certificate and exports PKCS#12",
              "t43 the client certificate is marked for client authentication",
              "t44 revoke by serial re-issues a CRL that lists that serial",
              "t45 the revoked certificate no longer verifies",
              "t46 pki refuses a device password used elsewhere and signs nothing",
               "t56 every leaf names its CA by key id (AKI), not only by name")
if not HAVE_OSSL:
    for name in PKI_CHECKS:
        check(name + " (skipped: no openssl)", True)
else:
    pkitmp = tempfile.mkdtemp(prefix="f50-pki-")
    atexit.register(lambda: shutil.rmtree(pkitmp, ignore_errors=True))
    # Two different passwords on purpose: the tool refuses a device certificate
    # whose password repeats the CA passphrase, so the suite cannot use one value.
    # ca-init is the one command where MESHBOX_PKI_NEW_PW *is* the CA passphrase.
    ca_pw, dev_pw = "tests-ca-passphrase", "tests-device-passphrase"
    env = dict(os.environ, PKI_DIR=pkitmp, MESHBOX_PKI_CA_PW=ca_pw,
               MESHBOX_PKI_NEW_PW=dev_pw)
    run = subprocess.run(("bash", pki, "ca-init"),
                         env=dict(env, MESHBOX_PKI_NEW_PW=ca_pw),
                         capture_output=True, text=True)
    check(PKI_CHECKS[0], run.returncode == 0, run.stderr[-300:])
    run = subprocess.run(("bash", pki, "server", "box-test", "IP:127.0.0.1",
                          "DNS:box-test"), env=env, capture_output=True, text=True)
    box_crt = os.path.join(pkitmp, "certs", "box-test.crt")
    san = subprocess.run(("openssl", "x509", "-in", box_crt, "-noout", "-ext",
                          "subjectAltName"), capture_output=True,
                         text=True).stdout if os.path.isfile(box_crt) else ""
    check(PKI_CHECKS[1], run.returncode == 0 and "127.0.0.1" in san
          and "box-test" in san, (run.stderr[-200:], san))
    run = subprocess.run(("bash", pki, "client", "maint-pc 2027"), env=env,
                         capture_output=True, text=True)
    p12 = os.path.join(pkitmp, "certs", "client-maint-pc-2027.p12")
    info = subprocess.run(("openssl", "pkcs12", "-in", p12, "-passin", "fd:0",
                           "-noout", "-info"), input=dev_pw + "\n",
                          capture_output=True,
                          text=True).stderr if os.path.isfile(p12) else ""
    check(PKI_CHECKS[2], run.returncode == 0 and os.path.isfile(p12)
          and "Iteration 200000" in info,
          (run.stderr[-200:], info.splitlines()[:2]))
    cli = os.path.join(pkitmp, "certs", "client-maint-pc-2027.crt")
    ek = subprocess.run(("openssl", "x509", "-in", cli, "-noout", "-text"),
                        capture_output=True, text=True).stdout
    check(PKI_CHECKS[3], "TLS Web Client Authentication" in ek, ek[-200:])
    # Chain building in a browser goes by name unless the leaf names the key.
    # Measured 2026-12-09: the CA was re-issued (new algorithm), the browser still
    # carried the old CA under the same CN, and a leaf without an AKI was chained to
    # it — NSS then refused the whole chain for the old CA's signature algorithm
    # while the leaf itself was RSA-signed. So every leaf carries AKI == CA SKI.
    ca_txt = subprocess.run(("openssl", "x509", "-in", os.path.join(pkitmp, "ca.crt"),
                             "-noout", "-text"), capture_output=True, text=True).stdout
    ski = re.search(r"Subject Key Identifier[^\n]*\n\s+([0-9a-fA-F:]+)", ca_txt)
    akis = []
    for crt in (box_crt, cli):
        txt = subprocess.run(("openssl", "x509", "-in", crt, "-noout", "-text"),
                             capture_output=True, text=True).stdout
        # openssl prints "keyid=AA:BB…" or, for a keyid-only AKI, the bare hex
        m = re.search(r"Authority Key Identifier[^\n]*\n\s+(?:keyid=)?([0-9a-fA-F:]+)", txt)
        akis.append(m.group(1).replace(":", "").upper() if m else None)
    check(PKI_CHECKS[7], ski is not None and all(a is not None for a in akis)
          and all(a == ski.group(1).replace(":", "").upper() for a in akis),
          (ski.group(1) if ski else None, akis))
    serial = subprocess.run(("openssl", "x509", "-in", cli, "-noout", "-serial"),
                            capture_output=True, text=True).stdout.strip().split("=")[1]
    run = subprocess.run(("bash", pki, "revoke", serial), env=env,
                         capture_output=True, text=True)
    crl_path = os.path.join(pkitmp, "crl", "ca.crl")
    check(PKI_CHECKS[4], run.returncode == 0 and os.path.isfile(crl_path)
          and serial in subprocess.run(("openssl", "crl", "-in", crl_path, "-noout", "-text"),
                                       capture_output=True, text=True).stdout,
          run.stderr[-300:])
    ver = subprocess.run(("openssl", "verify", "-CAfile", os.path.join(pkitmp, "ca.crt"),
                          "-crl_check", "-CRLfile", crl_path, cli),
                         capture_output=True, text=True)
    check(PKI_CHECKS[5], ver.returncode != 0 and "revoked" in (ver.stdout + ver.stderr),
          (ver.stdout + ver.stderr)[-200:])
    # Password discipline is the contract that makes "one password per device"
    # real instead of a comment. It has to abort before a key exists, which is
    # exactly where the first ceremony lost orphaned key material.
    env2 = dict(env, MESHBOX_PKI_NEW_PW=env["MESHBOX_PKI_CA_PW"])
    run = subprocess.run(("bash", pki, "client", "maint-taboo"), env=env2,
                         capture_output=True, text=True)
    left = [f for f in ("certs/client-maint-taboo.crt", "certs/client-maint-taboo.p12",
                        "private/client-maint-taboo.key", "client-maint-taboo.csr")
            if os.path.exists(os.path.join(pkitmp, f))]
    check(PKI_CHECKS[6], run.returncode != 0 and "already used" in run.stderr
          and not left, (run.returncode, run.stderr[-200:], left))
    shutil.rmtree(pkitmp, ignore_errors=True)

# ---------------------------------------------------------- 5. hygiene ------
# The markers are built here instead of written out, otherwise this file would
# trip its own scan (a real finding for the check, a silly one for the suite).
PEM_MARKERS = (b"PRIVATE KEY" + b"-" * 5, b"BEGIN " + b"CERTIFICATE")
pem = []
for root, dirs, files in os.walk(REPO):
    dirs[:] = [d for d in dirs if d not in (".git", "__pycache__")]
    for f in files:
        p = os.path.join(root, f)
        try:
            data = open(p, "rb").read()
        except OSError:
            continue
        if any(m in data for m in PEM_MARKERS):
            pem.append(os.path.relpath(p, REPO))
check("t47 no certificate or key material anywhere in the repo", not pem, pem[:5])

addr = []
for f in ("nginx-mesh-admin.conf", "nginx-mesh-admin-http.conf",
          "lighttpd-mesh-dashboard.conf", "meshbox-pki.sh"):
    txt = open(os.path.join(DEPLOY, f), encoding="utf-8").read()
    for m in re.finditer(r"\b(?!127\.0\.0\.1)(?!0\.0\.0\.0)\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b",
                         txt):
        addr.append((f, m.group(0)))
check("t48 F50 artifacts carry no device address (loopback only)", not addr, addr[:5])

# A public repo carries the mechanism, not the station: the F50 artifacts explain
# two boxes, and they may do that without naming them (the words below are built
# from parts so this file cannot trip its own scan).
MACHINE_NAMES = ("raspi" + "-sdr", "raspi" + "-mesh", "rasp" + "berrypi", "raspi" + "home")
names = []
for f in ("nginx-mesh-admin.conf", "nginx-mesh-admin-http.conf",
          "lighttpd-mesh-dashboard.conf", "meshbox-pki.sh"):
    txt = open(os.path.join(DEPLOY, f), encoding="utf-8").read()
    names += [(f, n) for n in MACHINE_NAMES if n in txt]
check("t49 F50 artifacts explain the boxes without naming a machine", not names, names[:5])

check("t50 FEATURES.md documents F50",
      re.search(r"^## F50 ·", open(FEATURES, encoding="utf-8").read(), re.M) is not None)

# The engine writes the admin page next to the public one, so it lands inside the
# public doc root (and on the primary box the engine's file is even written 666).
# Every public artifact must refuse it by name — and the admin artifact must not,
# otherwise the admin area serves nothing. Scanned per artifact so a future public
# listener cannot forget the rule.
NGINX_DENY = re.compile(r"location\s*=\s*/" + re.escape(ADMIN_PAGE)
                       + r"\s*\{\s*return 404", re.S)
LIGHT_DENY = re.compile(r'\$HTTP\["url"\]\s*=~\s*"\^/mesh/' + re.escape(ADMIN_PAGE[:-5])
                        + r'\\\.html\$"' r'\s*\{\s*url\.access-deny', re.S)
# Exactly ONE backslash, measured. On the second box (lighttpd 1.4.69) a doubled
# backslash - "meshbox-admin\\.html" - stays a literal backslash in the regex,
# so the condition never matches and the decoy admin page was served with HTTP
# 200 on :80. One backslash gives 403. The broken spelling must stay red here.
LIGHT_DENY_BAD = re.compile(r'\$HTTP\["url"\][^=]*=~\s*"[^"]*\\\\\.html\$"')
ADMIN_SERVE = re.compile(r"location\s*=\s*/" + re.escape(ADMIN_PAGE)
                         + r"\s*\{[^}]*try_files", re.S)
check("t51 public artifacts refuse the admin artifact, the admin one serves it",
      NGINX_DENY.search(nginx_public) is not None
      and LIGHT_DENY.search(lighttpd) is not None
      and ADMIN_SERVE.search(nginx_admin) is not None
      and LIGHT_DENY.search(nginx_admin) is None
      and NGINX_DENY.search(lighttpd) is None
      and LIGHT_DENY_BAD.search(lighttpd) is None
      and LIGHT_DENY_BAD.search(nginx_admin) is None,
      [ln for ln in nginx_public.splitlines() if ADMIN_PAGE in ln][:3])

# The split is only accepted when a measurement proves it, and the measurement must
# look at the real page: "/" answers a redirect on both boxes now, so checking "/"
# would be a false green.
drill = os.path.join(REPO, "tools", "f50-drill.sh")
drill_txt = open(drill, encoding="utf-8").read()
check("t52 drill measures the admin-artifact refusal and fetches the real page URL",
      ADMIN_PAGE in drill_txt and 'data-area="admin"' in drill_txt
      and 'page_url="$http_base/' + PUBLIC_PAGE + '"' in drill_txt
      and 'curl -s --max-time 20 "$page_url"' in drill_txt
      and subprocess.run(("bash", "-n", drill), capture_output=True,
                         text=True).returncode == 0,
      [ln for ln in drill_txt.splitlines() if "page_url" in ln][:4])

# F51: the engine names both files, and the doc-root redirect exists in the public
# artifacts with the name the engine really writes (a hand-written redirect to a
# name the engine no longer uses would 404 the dashboard).
check("t53 engine: the two areas are meshbox.html and meshbox-admin.html",
      mod.PUBLIC_PAGE_NAME == PUBLIC_PAGE and mod.ADMIN_PAGE_NAME == ADMIN_PAGE
      and os.path.basename(mod.admin_out_path()) == ADMIN_PAGE
      and os.path.basename(eng_default_out) == PUBLIC_PAGE,
      (mod.PUBLIC_PAGE_NAME, mod.ADMIN_PAGE_NAME, eng_default_out,
       mod.admin_out_path()))

NGINX_REDIRECT = re.compile(r"location\s*=\s*/\s*\{\s*return 302\s+/"
                            + re.escape(PUBLIC_PAGE) + r"\s*;", re.S)
LIGHT_REDIRECT = re.compile(r'url\.redirect\s*=\s*\(\s*"\^/mesh/\?\$"\s*=>\s*"/mesh/'
                            + re.escape(PUBLIC_PAGE) + r'"\s*\)', re.S)
check("t54 both public listeners redirect the doc root to the public page",
      NGINX_REDIRECT.search(nginx_public) is not None
      and LIGHT_REDIRECT.search(lighttpd) is not None
      and "mod_redirect" in lighttpd
      # measured: mod_redirect answers 301 unless url.redirect-code says otherwise,
      # and the old "temporary" => "enabled" key is accepted and ignored silently
      and "url.redirect-code = 302" in lighttpd
      and '"temporary" =>' not in lighttpd
      and ("/" + PUBLIC_PAGE) in nginx_admin,
      [ln for ln in nginx_public.splitlines() if "302" in ln][:2])

check("t55 the redirect target is exactly what the engine publishes",
      "/" + PUBLIC_PAGE in nginx_public and "/" + ADMIN_PAGE not in
      re.findall(r"return 302\s+(/\S+)", nginx_public)
      and mod.PUBLIC_PAGE_NAME == PUBLIC_PAGE,
      re.findall(r"return 302\s+(/\S+)", nginx_public))

# F54: the admin listener answers TLS 1.3 only. Measured 2026-12-11 BEFORE the
# change: both boxes accepted TLS 1.2 here (ECDHE-ECDSA-AES256-GCM-SHA384). What
# must stay true is that exactly one protocol line governs this vHost and that it
# names no version below 1.3 — the distro nginx.conf on the second box still lists
# TLSv1.0/1.1 (measured inert for this listener: the box's own OpenSSL answers old
# offers with "tlsv1 alert protocol version"), so a second protocol line inside
# this artifact would silently widen the door again.
protocols = re.findall(r"^\s*ssl_protocols\s+([^;]+);", nginx_admin, re.M)
check("t57 admin vHost pins ssl_protocols to TLSv1.3, once",
      protocols == ["TLSv1.3"], protocols)
check("t58 TLS floor: no version below 1.3 in the artifact, and the drill measures it",
      re.search(r"ssl_protocols[^;]*TLSv1(?:\.[0-2])?\s*;", nginx_admin) is None
      # the drill must assert the wire, not quote the config: a forced 1.2 attempt
      # that must NOT yield a TLSv1.2 session, and a forced 1.3 that must
      and 'openssl s_client -connect "$tls_host"' in drill_txt
      and "-tls1_2" in drill_txt and "-tls1_3" in drill_txt
      and "New, TLSv1\\.2," in drill_txt and 'bad "TLS 1.2 still accepted' in drill_txt,
      [ln for ln in nginx_admin.splitlines() if "ssl_protocols" in ln])

shutil.rmtree(tmp, ignore_errors=True)
print(f"\nF50: {count - failures} of {count} checks passed")
sys.exit(1 if failures else 0)
