#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# f50-drill.sh — acceptance drill for the public/admin split (F50).
#
# Run from an admin workstation after F50 is deployed on a box. Everything here
# is measured, nothing is trusted from the config text:
#
#   A. the public :80 server has no write route (POST => 404, measured on the box)
#   A2. the admin PAGE (neighbors-admin.html, written next to the public one) is
#       refused on the public listener: 403/404 and no admin content in the body
#   B. the admin :8443 listener refuses a connection without a client certificate
#   C. with our client certificate the admin page is served, badge included
#   D. the public page carries no write control at all
#   E. only with --write: one authorised write reaches the loopback service and
#      the access line names the certificate that was used
#
# Usage:
#   ./f50-drill.sh <ssh-host> <ssh-user> <http-base> <https-base> [<crt> <key>] [--write]
#
# <http-base> is the base the dashboard is served under — the page itself is
# fetched as <http-base>/neighbors.html, never as <http-base>/ (that is a welcome
# page on both boxes and would prove nothing).
#
# Example (addresses stay out of this file, they go on the command line):
#   ./f50-drill.sh HOST-A operator http://HOST-A http://HOST-A:8443 client.crt client.key
#   ./f50-drill.sh HOST-B operator http://HOST-B/mesh http://HOST-B:8443 client.crt client.key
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

# The dashboard is served as neighbors.html — NOT at the doc root, which on both
# boxes answers an unrelated station welcome page instead (measured 2026-12-08:
# title "<callsign> … MeshBox!"). Checking "/" would prove nothing: a welcome
# page has no buttons either. The admin artifact sits next to it in the same doc
# root, so its public path is derived from the same base.
http_base="${http_base%/}"; https_base="${https_base%/}"
base_path=$(printf '%s' "$http_base" | sed -E 's#^https?://[^/]+##')
page_url="$http_base/neighbors.html"
page_path="${base_path}/neighbors-admin.html"

crt=""; key=""; do_write=0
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

echo "== B: :8443 without a client certificate =="
code=$(box "curl -s -o /dev/null -w '%{http_code}' https://127.0.0.1:8443/ 2>/dev/null")
if [ -z "$code" ] || [ "$code" = "000" ]; then
    ok "TLS handshake without a client certificate is refused (no request at all)"
else
    bad "TLS without a client certificate was accepted (HTTP $code)"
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
    adm=$(curl -s --max-time 20 --cert "$crt" --key "$key" "$https_base/" 2>/dev/null)
    if printf '%s' "$adm" | grep -q 'data-area="admin"'; then
        ok "with a client certificate the admin page is served"
        if printf '%s' "$adm" | grep -q "admin area"; then
            ok "admin page shows its badge"
        else
            bad "admin badge missing"
        fi
        n=$(printf '%s' "$adm" | grep -c "fetch('/")
        if [ "$n" -ge 3 ]; then
            ok "admin page carries $n write calls"
        else
            bad "admin page carries only $n write calls"
        fi
    else
        bad "$https_base/ did not return the admin page (certificate accepted? nginx reloaded?)"
    fi

    if [ "$do_write" = "1" ]; then
        echo "== E: one authorised write, including its audit line =="
        r=$(curl -s --max-time 20 --cert "$crt" --key "$key" -X POST --data '' "$https_base/wlan-scan")
        case "$r" in
            *'"ok"'*) ok "POST /wlan-scan with a certificate: $r" ;;
            *)         note "POST /wlan-scan answered: ${r:-empty} (a 429 cooldown refusal is also correct)" ;;
        esac
        sleep 3
        line=$(box "journalctl -u mesh-time-sync --no-pager -n 20 2>/dev/null | grep wlan-scan | tail -1")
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

echo "== result: $pass ok, $fail failed =="
[ "$fail" -eq 0 ] || exit 1
