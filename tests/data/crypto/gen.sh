#!/bin/sh
# Regenerates the checked-in test keys and certificates (slice P of awslc-safe).  The
# tests embed the same text; rerun, then paste into std/crypto/testdata.charmi.
# Needs an openssl CLI (3.x).  Keys are throwaway; the password is "hunter2".
set -e
cd "$(dirname "$0")"
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out rsa.pkcs8.pem 2>/dev/null
openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out ec.pkcs8.pem
openssl genpkey -algorithm ED25519 -out ed25519.pkcs8.pem
for k in rsa ec ed25519; do openssl pkey -in $k.pkcs8.pem -pubout -out $k.spki.pem; done
openssl pkcs8 -topk8 -in ec.pkcs8.pem -out ec.enc.pem -passout pass:hunter2 -v2 aes-256-cbc
openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out ca.key.pem
openssl req -x509 -new -key ca.key.pem -subj "/CN=Test Root CA" -days 36500 -out ca.pem \
  -addext "basicConstraints=critical,CA:TRUE" -addext "keyUsage=critical,keyCertSign,cRLSign"
openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out other.key.pem
openssl req -x509 -new -key other.key.pem -subj "/CN=Other Root CA" -days 36500 -out other-ca.pem \
  -addext "basicConstraints=critical,CA:TRUE" -addext "keyUsage=critical,keyCertSign,cRLSign"
openssl req -new -key ec.pkcs8.pem -subj "/CN=web.example.org" -out leaf.csr
printf 'basicConstraints=CA:FALSE\nkeyUsage=digitalSignature\nextendedKeyUsage=serverAuth,clientAuth\nsubjectAltName=DNS:web.example.org,URI:spiffe://example.org/ns/web,IP:127.0.0.1\n' > leaf.ext
openssl x509 -req -in leaf.csr -CA ca.pem -CAkey ca.key.pem -CAcreateserial -days 36500 -extfile leaf.ext -out leaf.pem 2>/dev/null
rm -f leaf.csr leaf.ext ca.srl ca.key.pem other.key.pem
# A self-signed certificate for the test key whose validity ended in January 2020 (TLS expiry errors).
openssl req -x509 -new -key ec.pkcs8.pem -subj "/CN=web.example.org" -addext "subjectAltName=DNS:web.example.org" \
  -not_before 20200101000000Z -not_after 20200102000000Z -out expired.pem
