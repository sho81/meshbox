#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# meshbox-pki.sh — the certificate workshop for the meshbox admin area (F50).
#
# What this is for: the dashboard's write endpoints are served only on the mTLS
# listener :8443, so the box needs a CA of our own, one server certificate per
# box and one client certificate per admin device. Nothing produced here ever
# goes into the git repo: no key, no certificate, no CA. This file is the only
# PKI artefact in the repo.
#
#   ca-init                      create the offline CA (once)
#   server <box-name> [<SAN> ...]  box server cert (395 d, SANs from the args)
#   client <CN> [<CN> ...]       admin client cert + PKCS#12, one per admin device
#   sign-csr <csr-file> <CN>     sign a CSR that was made on the device
#   revoke <serial|crt-file>     put a certificate on the CRL and re-issue it
#   crl                          (re-)issue ca.crl
#   auth-check                   does the passphrase open the CA key? (no change)
#   list                         what is signed so far, and what is revoked
#   deploy-server <host> <user> [<box-name>]   copy box cert + CA + CRL to a box
#
# Rules this script keeps:
#   * the CA private key never leaves PKI_DIR and is never printed;
#   * no passphrase or password ever appears in argv (visible in `ps` and in
#     shell history): they are read from the terminal and handed to openssl on a
#     file descriptor;
#   * a password that guards key material is typed twice, at least 8 characters
#     long, and never reused inside one run — not as the CA passphrase, not as
#     another device's password;
#   * every leaf certificate is short-lived: 395 days, rotate BEFORE expiry;
#   * revocation is a CRL (nginx `ssl_crl` on both boxes): revoke + reload is the
#     emergency path, a CA swap is only needed if the CA itself is compromised.
#
# PKI_DIR defaults to ~/.meshbox-pki (chmod 700). Copy that directory to the NAS
# like every other key material, and NEVER into the repo. That copy is the whole
# recovery set: the CA key (openssl stores it encrypted), index.txt/serial/crlnumber
# + CRL (without them no revocation works), every certificate, and the PKCS#12
# files — which already are the client keys, sealed with their device passwords.
# The leaf keys of the boxes are deliberately not archived anywhere: losing them
# means `server <box> <SAN...>` + `deploy-server`, a few minutes and no secret to
# remember. An encrypted archive of our own would add a fourth passphrase and a
# lockout failure mode to protect the cheapest thing in this PKI.

set -euo pipefail

PKI_DIR="${PKI_DIR:-$HOME/.meshbox-pki}"
DAYS_CA=3950            # CA: ~11 years, still forces a CA ceremony eventually
DAYS_LEAF=395           # leaf certificates: one year, rotate before it expires
DAYS_CRL=90
CA_SUBJECT="${CA_SUBJECT:-/CN=meshbox admin CA}"
umask 077

die() { echo "meshbox-pki: $*" >&2; exit 1; }

need_dir() { [ -d "$PKI_DIR" ] || die "no CA in $PKI_DIR — run: $0 ca-init"; }

need_ca() {
    need_dir
    [ -f "$PKI_DIR/ca.crt" ] || die "ca.crt missing in $PKI_DIR"
    [ -f "$PKI_DIR/private/ca.key" ] || die "CA key missing (is this the offline copy?)"
    [ -f "$PKI_DIR/openssl.cnf" ] || die "openssl.cnf missing in $PKI_DIR"
}

CA_PW=""

# A wrong passphrase must never reach openssl mid-work: openssl would fail AFTER
# a key and a CSR were already generated, which leaves orphan key material and a
# confusing "bad decrypt" wall. So the passphrase is checked against the CA key
# first, and a typo is retried in the terminal instead of killing the run.
verify_ca_pw() {
    printf '%s\n' "$CA_PW" | openssl pkey -in "$PKI_DIR/private/ca.key" \
        -passin fd:0 -noout 2>/dev/null
}

ask_ca_pw() {
    # Never an argument. Terminal input, then handed to openssl on fd 0.
    # MESHBOX_PKI_CA_PW exists for the automated suite only: a secret in the
    # environment is worse than terminal input, so this is a test hook and not
    # the way to do real work.
    if [ -n "${MESHBOX_PKI_CA_PW:-}" ]; then
        CA_PW="$MESHBOX_PKI_CA_PW"
        verify_ca_pw || die "MESHBOX_PKI_CA_PW does not open $PKI_DIR/private/ca.key"
        return
    fi
    local tries=0
    while [ "$tries" -lt 3 ]; do
        tries=$((tries + 1))
        read -rs -p "CA passphrase: " CA_PW; echo
        verify_ca_pw && return
        CA_PW=""
        echo "meshbox-pki: that passphrase does not open $PKI_DIR/private/ca.key —" \
            "nothing has been signed (attempt $tries of 3)." >&2
    done
    die "no valid CA passphrase; nothing was signed"
}

# Passwords for key material: typed twice, at least 8 characters, and never the
# same twice in one run — the caller passes the passwords that are already taken
# (for a client certificate that includes the CA passphrase, which is exactly the
# value people re-type by habit). Nothing is stored: the comparison list lives in
# memory only, so a NAS copy of PKI_DIR can never leak these passwords.
ask_new_pw() {   # $1 = prompt, rest = passwords that must NOT be reused
    local prompt="$1"; shift
    local a b tries=0
    NEW_PW=""
    if [ -z "${MESHBOX_PKI_NEW_PW:-}" ]; then
        while [ "$tries" -lt 3 ]; do
            tries=$((tries + 1))
            read -rs -p "$prompt" a; echo
            read -rs -p "$prompt (again): " b; echo
            if [ "$a" != "$b" ]; then
                echo "meshbox-pki: the two entries did not match (attempt $tries of 3)." >&2
                continue
            fi
            if [ "${#a}" -lt 8 ]; then
                echo "meshbox-pki: at least 8 characters — this password guards a private" \
                    "key (attempt $tries of 3)." >&2
                continue
            fi
            NEW_PW="$a"; break
        done
        [ -n "$NEW_PW" ] || die "no usable password; nothing was signed"
    else
        NEW_PW="$MESHBOX_PKI_NEW_PW"
    fi
    local taken
    for taken in "$@"; do
        if [ "$NEW_PW" = "$taken" ]; then
            die "that password was already used in this run — every device gets its" \
                "own, and it is not the CA passphrase"
        fi
    done
    return 0
}

# openssl with the CA passphrase on fd 0 (works for -passin and -pass file:)
with_ca_pw() { printf '%s\n' "$CA_PW" | openssl "$@" -passin fd:0; }

# ---------------------------------------------------------------- ca-init ---
cmd_ca_init() {
    mkdir -p "$PKI_DIR"/{private,certs,crl,newcerts}
    chmod 700 "$PKI_DIR" "$PKI_DIR/private"
    [ -f "$PKI_DIR/ca.crt" ] && die "CA already exists in $PKI_DIR (refusing to overwrite)"

    cat > "$PKI_DIR/openssl.cnf" <<EOF
# generated by meshbox-pki.sh — F50 admin CA for the meshbox dashboard
[ ca ]
default_ca = meshbox_ca

[ meshbox_ca ]
dir               = $PKI_DIR
database          = \$dir/index.txt
new_certs_dir     = \$dir/newcerts
certificate       = \$dir/ca.crt
private_key       = \$dir/private/ca.key
serial            = \$dir/serial
crlnumber         = \$dir/crlnumber
default_md        = sha256
default_days      = $DAYS_LEAF
default_crl_days  = $DAYS_CRL
preserve          = no
policy            = policy_cn
email_in_dn       = no
unique_subject    = no
copy_extensions   = none

[ policy_cn ]
commonName        = supplied

[ v3_ca ]
basicConstraints = critical,CA:TRUE,pathlen:0
keyUsage         = critical,keyCertSign,cRLSign
subjectKeyIdentifier = hash

# Every leaf names its CA by KEY ID, not only by name. Measured reason
# (2026-12-09): after the CA was re-issued, the browser still carried the previous
# CA under the same subject CN. A leaf without an authorityKeyIdentifier is chained
# by subject name, so NSS picked the old (Ed25519-signed) CA and answered
# SEC_ERROR_CERT_SIGNATURE_ALGORITHM_DISABLED for a leaf that was itself signed
# RSA/SHA-256. AKI makes that collision impossible; give a new CA generation also a
# distinguishable CN (CA_SUBJECT="/CN=meshbox admin CA 2026-12") so the two never
# look alike in a trust store.
[ v3_server ]
basicConstraints = CA:FALSE
keyUsage         = critical,digitalSignature,keyEncipherment
extendedKeyUsage = serverAuth
authorityKeyIdentifier = keyid:always,issuer

[ v3_client ]
basicConstraints = CA:FALSE
keyUsage         = critical,digitalSignature
extendedKeyUsage = clientAuth
authorityKeyIdentifier = keyid:always,issuer
EOF

    : > "$PKI_DIR/index.txt"
    echo 1000 > "$PKI_DIR/serial"
    echo 1000 > "$PKI_DIR/crlnumber"

    echo "Creating the offline CA (RSA 3072). Its passphrase protects the whole"
    echo "admin area: lose it and every certificate must be re-issued."
    echo "Why RSA and not Ed25519 (measured 2026-12-09): an Ed25519 CA signs a chain that"
    echo "openssl s_client verifies ("Verify return code: 0") and that nginx serves"
    echo "correctly, but Firefox/NSS refuses the page with"
    echo "SEC_ERROR_CERT_SIGNATURE_ALGORITHM_DISABLED - NSS does not accept an Ed25519"
    echo "certificate signature in a chain it has to build. A CA that the admin browser"
    echo "cannot verify is unusable, so the CA is RSA; the LEAVES stay ECDSA P-256"
    echo "(small, fast, and both nginx and Firefox accept an ECDSA leaf under an RSA CA)."
    ask_new_pw "CA passphrase"
    printf '%s\n' "$NEW_PW" | openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 \
        -aes-256-cbc -out "$PKI_DIR/private/ca.key" -pass fd:0
    printf '%s\n' "$NEW_PW" | openssl req -x509 -new \
        -key "$PKI_DIR/private/ca.key" -passin fd:0 \
        -days "$DAYS_CA" -sha256 -subj "$CA_SUBJECT" -extensions v3_ca \
        -config "$PKI_DIR/openssl.cnf" -out "$PKI_DIR/ca.crt"
    NEW_PW=""
    echo "CA created: $(openssl x509 -in "$PKI_DIR/ca.crt" -noout -subject | cut -d= -f2-)  valid until $(openssl x509 -in "$PKI_DIR/ca.crt" -noout -enddate | cut -d= -f2-)"
    echo "Back up $PKI_DIR to the NAS now; the boxes never get this directory."
}

# ------------------------------------------------------------------ sign ---
# `openssl ca` (not plain x509 -req) keeps index.txt — that is what makes a CRL
# possible later, and a CRL is the cheap emergency path.
sign_csr_file() {   # $1 = csr, $2 = out crt, $3 = extension section, [$4 = extfile]
    # CA_PW is already asked and verified by the calling command (ask_ca_pw).
    if [ -n "${4:-}" ]; then
        with_ca_pw ca -batch -config "$PKI_DIR/openssl.cnf" -extfile "$4" \
            -extensions "$3" -days "$DAYS_LEAF" -notext -md sha256 \
            -in "$1" -out "$2"
    else
        with_ca_pw ca -batch -config "$PKI_DIR/openssl.cnf" -extensions "$3" \
            -days "$DAYS_LEAF" -notext -md sha256 -in "$1" -out "$2"
    fi
}

cmd_server() {
    need_ca
    box="${1:-}"; [ -n "$box" ] || die "usage: $0 server <box-name> [<SAN> ...]"
    shift
    # OpenSSL 3 (both boxes) verifies the server certificate by subjectAltName —
    # a CN alone is rejected by curl/nginx clients. So the addresses this box is
    # actually reached by go on the command line (IP:..., DNS:...) and live only
    # in this local PKI directory, never in the repo.
    #   example: $0 server HOST-A IP:<lan-address> IP:<hamnet-address> DNS:HOST-A.local
    key="$PKI_DIR/private/$box.key"; csr="$PKI_DIR/$box.csr"; crt="$PKI_DIR/certs/$box.crt"
    [ -f "$crt" ] && die "$crt exists — revoke it first if you mean to replace it"
    # An earlier attempt that failed (typo in the CA passphrase) may have left a
    # key and a CSR behind: replacing them is safe, nothing was ever signed.
    [ -f "$key" ] && echo "# replacing key/CSR of an earlier attempt for '$box'" >&2
    # The key is generated here and shipped to the box over ssh; the box never
    # holds a CA. ECDSA P-256: small, and both nginx versions on our boxes speak it.
    ask_ca_pw
    openssl genpkey -algorithm ec -pkeyopt ec_paramgen_curve:prime256v1 -out "$key"
    openssl req -new -key "$key" -subj "/CN=$box" -out "$csr"
    ext="$PKI_DIR/$box.ext"
    {
        echo "[ v3_server ]"
        echo "basicConstraints = CA:FALSE"
        echo "keyUsage         = critical,digitalSignature,keyEncipherment"
        echo "extendedKeyUsage = serverAuth"
        # AKI: see the note in the CA config — a leaf must name its CA by key id.
        echo "authorityKeyIdentifier = keyid:always,issuer"
        if [ $# -gt 0 ]; then
            echo "subjectAltName = $(IFS=,; echo "$*")"
        else
            echo "subjectAltName = DNS:$box"
            echo "# no SAN given: only '$box' will verify — pass the box addresses!" >&2
        fi
    } > "$ext"
    sign_csr_file "$csr" "$crt" v3_server "$ext"
    CA_PW=""
    openssl verify -CAfile "$PKI_DIR/ca.crt" "$crt"
    echo "box certificate: $crt   (SAN: $(openssl x509 -in "$crt" -noout -ext subjectAltName 2>/dev/null | tail -1 | tr -d ' '))"
    echo "key:           $key"
    echo "deploy: $0 deploy-server <ssh-host> <ssh-user> $box"
}

cmd_client() {
    need_ca
    # One run, one certificate per admin device: `client maint-pc maint-laptop`.
    # Doing both in one process is what makes the "every device gets its own
    # password" rule checkable — the list of used passwords lives in memory and
    # nothing about them is written anywhere.
    [ $# -ge 1 ] || die "usage: $0 client <CN> [<CN> ...] — one certificate per device"
    for cn in "$@"; do
        slug=$(echo "$cn" | tr -cs 'A-Za-z0-9' '-' | sed 's/^-*//;s/-*$//')
        [ -f "$PKI_DIR/certs/client-$slug.crt" ] &&
            die "$PKI_DIR/certs/client-$slug.crt exists — revoke it first if you mean to replace it"
    done
    ask_ca_pw
    # All passwords first, then all signing: a refused or mistyped password can
    # then never leave a half-finished set of certificates behind.
    local used=() pws=() cn slug
    for cn in "$@"; do
        ask_new_pw "PKCS#12 password for '$cn' (protects the key on the way to the device)" \
            "$CA_PW" "${used[@]}"
        pws+=("$NEW_PW"); used+=("$NEW_PW"); NEW_PW=""
    done
    local i=0 pw
    for cn in "$@"; do
        slug=$(echo "$cn" | tr -cs 'A-Za-z0-9' '-' | sed 's/^-*//;s/-*$//')
        key="$PKI_DIR/private/client-$slug.key"; csr="$PKI_DIR/client-$slug.csr"
        crt="$PKI_DIR/certs/client-$slug.crt"; p12="$PKI_DIR/certs/client-$slug.p12"
        pw="${pws[$i]}"; i=$((i + 1))
        openssl genpkey -algorithm ec -pkeyopt ec_paramgen_curve:prime256v1 -out "$key"
        openssl req -new -key "$key" -subj "/CN=$cn" -out "$csr"
        sign_csr_file "$csr" "$crt" v3_client
        # -iter: the default 2048 iterations is a 1990s number for a file that
        # carries a private key; 200000 costs 60 ms here and slows down guesses.
        printf '%s\n' "$pw" | openssl pkcs12 -export -inkey "$key" -in "$crt" \
            -certfile "$PKI_DIR/ca.crt" -name "$cn" -iter 200000 -out "$p12" -passout fd:0
        # Prove the file opens with that password before it is carried to a device.
        printf '%s\n' "$pw" | openssl pkcs12 -in "$p12" -passin fd:0 -info -noout >/dev/null ||
            die "$p12 does not open with the password just entered — fix the password, not the file"
        echo "client certificate: $crt"
        echo "import file:        $p12"
    done
    CA_PW=""
    echo "The .p12 files contain private keys: move them over a channel you trust,"
    echo "delete them on the way, and never put a password into a commit or a file."
}

cmd_sign_csr() {
    need_ca
    csr="${1:-}"; cn="${2:-}"
    [ -n "$csr" ] && [ -n "$cn" ] || die "usage: $0 sign-csr <csr-file> <CN>"
    [ -f "$csr" ] || die "no such csr: $csr"
    slug=$(echo "$cn" | tr -cs 'A-Za-z0-9' '-' | sed 's/^-*//;s/-*$//')
    crt="$PKI_DIR/certs/client-$slug.crt"
    ask_ca_pw
    sign_csr_file "$csr" "$crt" v3_client
    CA_PW=""
    echo "signed: $crt (public part only) — the device keeps its own key"
}

issue_crl() {
    mkdir -p "$PKI_DIR/crl"
    with_ca_pw ca -config "$PKI_DIR/openssl.cnf" -gencrl -out "$PKI_DIR/crl/ca.crl" \
        -crldays "$DAYS_CRL" -batch
    echo "CRL: $PKI_DIR/crl/ca.crl  (box side: /etc/meshbox/pki/ca.crl, nginx ssl_crl)"
}

cmd_crl() { need_ca; ask_ca_pw; issue_crl; CA_PW=""; }

cmd_auth_check() {
    need_ca
    ask_ca_pw
    CA_PW=""
    echo "the CA passphrase opens $PKI_DIR/private/ca.key — signing will work"
}

cmd_revoke() {
    need_ca
    arg="${1:-}"; [ -n "$arg" ] || die "usage: $0 revoke <serial-hex | certificate-file>"
    # `openssl ca -revoke` wants the certificate FILE, so a serial is looked up
    # in our own certs/ first — that mapping is exactly why signing goes through
    # `openssl ca` and not plain x509 -req.
    if [ -f "$arg" ]; then
        crt="$arg"
    else
        serial=$(echo "$arg" | tr 'a-f' 'A-F')
        crt=""
        for f in "$PKI_DIR"/certs/*.crt; do
            [ -e "$f" ] || continue
            if [ "$(openssl x509 -in "$f" -noout -serial | cut -d= -f2)" = "$serial" ]; then
                crt="$f"; break
            fi
        done
        [ -n "$crt" ] || die "no certificate with serial $arg under $PKI_DIR/certs"
    fi
    echo "revoking: $crt"
    ask_ca_pw
    with_ca_pw ca -config "$PKI_DIR/openssl.cnf" -revoke "$crt" -batch
    issue_crl
    CA_PW=""
    echo "Now: copy ca.crl to BOTH boxes and reload nginx. That is the whole"
    echo "emergency path — target under 5 minutes, no CA swap needed."
}

cmd_list() {
    need_dir
    echo "== signed (index.txt; V=valid, R=revoked) =="
    [ -s "$PKI_DIR/index.txt" ] && cat "$PKI_DIR/index.txt" || echo "(nothing yet)"
    echo "== certificates =="
    for f in "$PKI_DIR"/certs/*.crt; do
        [ -e "$f" ] || continue
        printf '%s  %s\n' "$(openssl x509 -in "$f" -noout -serial | cut -d= -f2-)" \
            "$(openssl x509 -in "$f" -noout -subject | cut -d= -f2-)"
    done
    echo "== CRL =="
    if [ -f "$PKI_DIR/crl/ca.crl" ]; then
        openssl crl -in "$PKI_DIR/crl/ca.crl" -noout -lastupdate -nextupdate
        openssl crl -in "$PKI_DIR/crl/ca.crl" -noout -text |
            awk '/Revoked Certificates/,/^ *Signature Algorithm/' | grep -E "Serial Number" ||
            echo "(no revoked certificate in it)"
    else
        echo "(no CRL yet — run: $0 crl)"
    fi
}

cmd_deploy_server() {
    need_ca
    host="${1:-}"; user="${2:-}"
    [ -n "$host" ] && [ -n "$user" ] || die "usage: $0 deploy-server <ssh-host> <ssh-user> [<box-name>]"
    box="${3:-$host}"
    crt="$PKI_DIR/certs/$box.crt"; key="$PKI_DIR/private/$box.key"
    [ -f "$crt" ] && [ -f "$key" ] || die "no box certificate for '$box' — run: $0 server $box"
    ask_ca_pw; issue_crl; CA_PW=""
    tmp=$(mktemp -d)
    cp "$crt" "$key" "$PKI_DIR/ca.crt" "$PKI_DIR/crl/ca.crl" "$tmp/"
    mv "$tmp/$box.crt" "$tmp/box.crt"; mv "$tmp/$box.key" "$tmp/box.key"
    ssh "$user@$host" 'sudo -n mkdir -p /etc/meshbox/pki && sudo -n chmod 750 /etc/meshbox/pki'
    scp -q "$tmp"/ca.crt "$tmp"/ca.crl "$tmp"/box.crt "$tmp"/box.key "$user@$host":/tmp/
    # keys: root:www-data 640 (nginx reads it as root at start; the group is what
    # makes a reload by a non-root operator possible); everything else world-readable.
    ssh "$user@$host" '
        cd /tmp &&
        sudo -n install -m 644 -o root -g root ca.crt ca.crl box.crt /etc/meshbox/pki/ &&
        sudo -n install -m 640 -o root -g www-data box.key /etc/meshbox/pki/box.key &&
        sudo -n rm -f /tmp/ca.crt /tmp/ca.crl /tmp/box.crt /tmp/box.key &&
        sudo -n ls -l /etc/meshbox/pki/'
    rm -rf "$tmp"
    echo "installed /etc/meshbox/pki/{ca.crt,ca.crl,box.crt,box.key} on $host"
}

case "${1:-help}" in
    ca-init)       cmd_ca_init ;;
    server)        shift; cmd_server "$@" ;;
    client)        shift; cmd_client "$@" ;;
    sign-csr)      cmd_sign_csr "${2:-}" "${3:-}" ;;
    revoke)        cmd_revoke "${2:-}" ;;
    crl)           cmd_crl ;;
    auth-check)    cmd_auth_check ;;
    list)          cmd_list ;;
    deploy-server) cmd_deploy_server "${2:-}" "${3:-}" "${4:-}" ;;
    *) awk '/^# Rules/{exit} /^#   /{sub(/^#   /, ""); print}' "$0" ;;
esac
