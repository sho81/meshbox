#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# f50-drill.sh — acceptance drill for the public/admin split (F50).
#
# Run from an admin workstation after F50 is deployed on a box. Everything here
# is measured, nothing is trusted from the config text:
#
#   A. the public :80 server has no write route (POST => 404, measured on the box)
#   A2. the admin PAGE (meshbox-admin.html, written next to the public one) is
#       refused on the public listener: 403/404 and no admin content in the body
#   A3. the doc root leads to the public page (redirect, and the target is the
#       page checked in D)
#   B. the admin :8443 listener refuses a connection without a client certificate
#   C. with our client certificate the admin page is served, badge included
#   D. the public page carries no write control at all
#   E. only with --write: one authorised write reaches the loopback service and
#      the access line names the certificate that was used
#   F. the admin listener answers TLS 1.3 and refuses TLS 1.2 (F54, measured with
#      openssl; the chain half of F needs F50_CA)
#
# Usage:
#   ./f50-drill.sh <ssh-host> <ssh-user> <http-base> <https-base> [<crt> <key>] [--write]
#
# <http-base> is the base the dashboard is served under — the page itself is
# fetched as <http-base>/meshbox.html, plus checked once as <http-base>/ (A3).
#
# Example (addresses stay out of this file, they go on the command line):
#   ./f50-drill.sh HOST-A operator http://HOST-A https://HOST-A:8443 client.crt client.key
#   ./f50-drill.sh HOST-B operator http://HOST-B/mesh https://HOST-B:8443 client.crt client.key
#
# Nothing on the box is changed by this script. --write performs exactly one
# write, the harmless WLAN-scan marker — never a clock change. A refused foreign
# CA is covered by tests/test-f50.py (t32), not here: it needs a second CA.
set -u

usage() {
    echo "usage: $0 <ssh-host> <ssh-user> <http-base> <https-base> [<crt> <key>] [--write]"
    exit 2
}
[ $# -ge 4 ] || usage
host="$1"; user="$2"; http_base="$3"; https_base="$4"; shift 4

# F51: the doc root answers with a redirect to the public page, so "/" is worth
# measuring now. Before F51 it answered an unrelated station welcome page, and
# checking "/" then proved nothing (a welcome page has no buttons either). The
# engine writes meshbox-admin.html next to meshbox.html, in the same doc root, so
# the admin artifact's public path is derived from the same base.
http_base="${http_base%/}"; https_base="${https_base%/}"
base_path=$(printf '%s' "$http_base" | sed -E 's#^https?://[^/]+##')
page_url="$http_base/meshbox.html"
page_path="${base_path}/meshbox-admin.html"

crt=""; key=""; do_write=0
# Our CA is not a system trust anchor, so the workstation needs it explicitly:
#   F50_CA=~meshbox-pki/ca.crt ./f50-drill.sh ...
ca="${F50_CA:-}"
while [ $# -gt 0 ]; do
    case "$1" in
        --write) do_write=1 ;;
        *) if [ -z "$crt" ]; then crt="$1"; else key="$1"; fi ;;
    esac
    shift
done

pass=0; fail=0
ok()   { echo "  ok     $*"; pass=$((pass + 1)); }
bad()  { echo "  FAILED $*"; fail=$((fail + 1)); }
note() { echo "  note   $*"; }

box() { ssh -o BatchMode=yes "$user@$host" "$@"; }

CA_OPT=()
if [ -n "$ca" ]; then CA_OPT=(--cacert "$ca"); fi

echo "== A: no write route on :80 (measured on the box itself) =="
for p in settime keymap-update wlan-scan apt-probe; do
    code=$(box "curl -s -o /dev/null -w '%{http_code}' -X POST --data '' http://127.0.0.1:80/$p" 2>/dev/null)
    if [ "$code" = "404" ]; then
        ok "POST /$p on :80 => 404"
    else
        bad "POST /$p on :80 => ${code:-no HTTP answer}"
    fi
done

echo "== A2: the admin PAGE is refused on the public listener =="
# The engine writes neighbors-admin.html next to the public page, i.e. inside the
# public doc root, and on the primary box that file is even written 666. So the
# question is not whether the file is readable — it is whether the public server
# serves it. 404 (nginx) and 403 (lighttpd) are both fine; admin content is not.
adm_pub=$(box "curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1$page_path" 2>/dev/null)
adm_body=$(box "curl -s --max-time 20 http://127.0.0.1$page_path" 2>/dev/null)
if printf '%s' "$adm_body" | grep -q 'data-area="admin"'; then
    bad "$page_path serves the admin page on the public listener (HTTP ${adm_pub:-?})"
elif [ "$adm_pub" = "404" ] || [ "$adm_pub" = "403" ]; then
    ok "GET $page_path on the public listener => $adm_pub, no admin content"
else
    bad "$page_path answered $adm_pub (expected 403/404) — check the public artifact"
fi

# F51: the doc root must lead to the public page. Measured on the box: a 3xx whose
# Location is the public page name, and following it really yields the public page
# (not the admin page, not the old welcome page).
root_path="${base_path:-}/"
loc=$(box "curl -s -o /dev/null -w '%{http_code} %{redirect_url}' http://127.0.0.1$root_path" 2>/dev/null)
r_code=${loc%% *}; r_loc=${loc#* }
r_body=$(box "curl -sL --max-time 20 http://127.0.0.1$root_path" 2>/dev/null)
# 302 exactly: a 301 would sit in every browser cache the day the target moves,
# and on the lighttpd box 301 is the DEFAULT (url.redirect-code is what changes it).
case "$r_code" in
    302)
        if printf '%s' "$r_loc" | grep -q '/meshbox\.html$'; then
            ok "GET $root_path => $r_code, Location ends in /meshbox.html"
        else
            bad "GET $root_path => $r_code but Location is '$r_loc' (expected /meshbox.html)"
        fi ;;
    200)
        if printf '%s' "$r_body" | grep -q 'data-area="public"'; then
            note "GET $root_path serves the public page directly (no redirect)"
        else
            bad "GET $root_path => 200 with no public page (welcome page still first?)"
        fi ;;
    301|303|307|308) bad "GET $root_path => $r_code (302 expected; lighttpd needs url.redirect-code)" ;;
    *) bad "GET $root_path => ${r_code:-no HTTP answer}" ;;
esac
if printf '%s' "$r_body" | grep -q 'data-area="public"' \
   && ! printf '%s' "$r_body" | grep -qE 'settime|keymap-update|wlan-scan|apt-probe'; then
    ok "following $root_path reaches the public page, no write control"
else
    bad "following $root_path does not reach a clean public page"
fi

echo "== B: :8443 without a client certificate =="
# Measured 2026-12-08 (nginx 1.26.3, TLSv1.3): the handshake completes and nginx
# answers 400 "No required SSL certificate was sent" - with TLSv1.3 client auth
# happens after the handshake, so "no connection at all" is NOT what to expect.
# Either refusal is fine; anything that reaches a location is not.
code=$(box "curl -s -o /dev/null -w '%{http_code}' https://127.0.0.1:8443/ 2>/dev/null")
body=$(box "curl -sk --max-time 10 https://127.0.0.1:8443/ 2>/dev/null")
if printf '%s' "$body" | grep -q 'data-area="admin"'; then
    bad ":8443 served the admin page without a client certificate"
elif [ -z "$code" ] || [ "$code" = "000" ] || [ "$code" = "400" ]; then
    ok "no client certificate => refused (HTTP ${code:-no answer})"
else
    bad "no client certificate => HTTP $code (expected no answer or 400)"
fi

echo "== C/D: page content =="
pub=$(curl -s --max-time 20 "$page_url" 2>/dev/null)
if [ -n "$pub" ]; then
    hits=$(printf '%s' "$pub" | grep -oE "settime|keymap-update|wlan-scan|apt-probe" | sort -u | tr '\n' ' ')
    if [ -z "$hits" ]; then
        ok "public page names no write endpoint"
    else
        bad "public page names: $hits"
    fi
    if printf '%s' "$pub" | grep -q "<button"; then
        bad "public page contains a button"
    else
        ok "public page contains no button"
    fi
    if printf '%s' "$pub" | grep -q 'data-area="public"'; then
        ok "page labels itself public"
    else
        bad "public label missing (engine deployed with F50?)"
    fi
else
    bad "$page_url returns nothing"
fi

if [ -n "$crt" ] && [ -n "$key" ]; then
    adm=$(curl -s --max-time 20 "${CA_OPT[@]}" --cert "$crt" --key "$key" "$https_base/" 2>/dev/null)
    if printf '%s' "$adm" | grep -q 'data-area="admin"'; then
        ok "with a client certificate the admin page is served"
        if printf '%s' "$adm" | grep -q "admin area"; then
            ok "admin page shows its badge"
        else
            bad "admin badge missing"
        fi
        calls=$(printf '%s' "$adm" | grep -oE "fetch\('/[^']*'" | sed "s#fetch('/##" | tr -d "'" | tr '\n' ' ')
        n=$(printf '%s' "$calls" | wc -w)
        # Which controls exist is box policy, not an F50 contract: the engine hides
        # the WLAN scan when the box has no working WLAN interface (measured on the
        # second box: wlan0=DOWN) and the package probe when its service is absent.
        if [ "$n" -ge 1 ]; then
            ok "admin page carries $n write call(s): $calls"
        else
            bad "admin page carries no write call at all"
        fi
    else
        bad "$https_base/ did not return the admin page (certificate accepted? nginx reloaded?)"
    fi

    if [ "$do_write" = "1" ]; then
        echo "== E: one authorised write, including its audit line =="
        # The WLAN-scan marker is the only write this drill performs - never a clock
        # change. On a box without a working WLAN interface the engine drops the
        # marker ("no working WLAN interface"), which is still the proof we want:
        # the HTTP layer accepted the certificate and audited it.
        r=$(curl -s --max-time 20 "${CA_OPT[@]}" --cert "$crt" --key "$key" -X POST --data '' "$https_base/wlan-scan")
        case "$r" in
            *'"ok"'*) ok "POST /wlan-scan with a certificate: $r" ;;
            *)         note "POST /wlan-scan answered: ${r:-empty} (a 429 cooldown refusal is also correct)" ;;
        esac
        sleep 3
        # The ssh user is not always root (the second box has no root login and the
        # service log needs privileges), so try the privileged read first and fall
        # back to the plain one and to the access log.
        line=$(box "sudo -n journalctl -u mesh-time-sync --no-pager -n 20 2>/dev/null | grep wlan-scan | tail -1")
        [ -n "$line" ] || line=$(box "journalctl -u mesh-time-sync --no-pager -n 20 2>/dev/null | grep wlan-scan | tail -1")
        [ -n "$line" ] || line=$(box "tail -n 200 /var/log/lighttpd/access.log 2>/dev/null | grep wlan-scan | tail -1")
        if printf '%s' "$line" | grep -q 'admin="CN='; then
            ok "audit names the certificate: $line"
        else
            bad "audit line names no certificate: ${line:-none}"
        fi
    else
        note "no --write: the audit path (E) stays unproven"
    fi
else
    note "no crt/key given: C and E skipped (the admin area needs a client certificate)"
fi

echo "== F: the admin listener speaks TLS 1.3 and nothing older =="
# F54. Measured 2026-12-11 before the change: TLS 1.2 was accepted on both boxes,
# so "TLS 1.3 only" was a claim about a config line, not a property of the wire.
# The alert number is OpenSSL-version dependent (40 handshake failure on a client
# that offered a disabled group, 70 protocol version on an old TLS 1.0/1.1 offer),
# so nothing here pins an alert text - only the handshake outcome is asserted.
# No client certificate is needed: nginx asks for it AFTER the handshake (check B),
# so the protocol decision is measurable on its own.
tls_host=$(printf '%s' "$https_base" | sed -E 's#^https://##')
tls_ca=()
[ -n "$ca" ] && tls_ca=(-CAfile "$ca")
if [ -n "$tls_host" ] && command -v openssl >/dev/null 2>&1; then
    old=$(openssl s_client -connect "$tls_host" "${tls_ca[@]}" -tls1_2 </dev/null 2>&1)
    new=$(openssl s_client -connect "$tls_host" "${tls_ca[@]}" -tls1_3 </dev/null 2>&1)
    if printf '%s' "$old" | grep -q 'New, TLSv1\.2,'; then
        bad "TLS 1.2 still accepted on $https_base ($(printf '%s' "$old" | grep -m1 'Cipher is'))"
    else
        ok "TLS 1.2 refused on $https_base"
    fi
    if printf '%s' "$new" | grep -q 'New, TLSv1\.3,'; then
        if [ -n "$ca" ]; then
            if printf '%s' "$new" | grep -q 'Verify return code: 0'; then
                ok "TLS 1.3 works on $https_base and the chain verifies against our CA"
            else
                bad "TLS 1.3 handshake on $https_base does not verify against $ca"
            fi
        else
            ok "TLS 1.3 works on $https_base (F50_CA not set: chain not checked)"
        fi
    else
        bad "TLS 1.3 refused on $https_base"
    fi
else
    note "no https base or no openssl on this workstation: F skipped"
fi

echo "== result: $pass ok, $fail failed =="
[ "$fail" -eq 0 ] || exit 1
