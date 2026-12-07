"""Fetch a certificate from S3 and verify its detached signature, from inside the agent container.

The runtime container has no `gpg`; this one has both `gpg` and the keyring, and can reach the S3
endpoint, so a signature that verifies here is verified against the bytes the bucket actually holds.

Usage: probe_verify_signature.py <download_url> <verify_uuid>
"""
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request

def internal(target):
    return target.replace("localhost:4566", INSIDE).replace("127.0.0.1:4566", INSIDE)


url, verify_uuid = sys.argv[1], sys.argv[2]

INSIDE = "localstack:4566"

results = []


def check(name, ok, detail=""):
    results.append(ok)
    print("%-58s %s%s" % (name, "PASS" if ok else "FAIL", ("  " + detail) if detail else ""), flush=True)


with urllib.request.urlopen(internal(url), timeout=60) as response:
    pdf = response.read()
    check("the PDF is served from S3", response.status == 200 and pdf.startswith(b"%PDF-"), "%d bytes" % len(pdf))

base = url.split("/downloads/", 1)[0] + "/cert/%s/" % verify_uuid
name = url.rsplit("/", 1)[-1]
with urllib.request.urlopen(internal(base + name + ".sig"), timeout=30) as response:
    sig = response.read()
    check("the signature is served from S3", len(sig) == 488, "%d bytes" % len(sig))

with tempfile.TemporaryDirectory() as work:
    pdf_path, sig_path = work + "/cert.pdf", work + "/cert.pdf.sig"
    with open(pdf_path, "wb") as fh:
        fh.write(pdf)
    with open(sig_path, "wb") as fh:
        fh.write(sig)
    verdict = subprocess.run(
        ["gpg", "--homedir", "/edx/app/certs/gnupg", "--verify", sig_path, pdf_path],
        capture_output=True,
        text=True,
    )
    text = verdict.stderr + verdict.stdout
    check("the signature verifies against the served PDF", "Good signature" in text)
    if "Good signature" not in text:
        print(text[-600:])

for page in ("verify.html", "valid.html"):
    with urllib.request.urlopen(internal(base + page), timeout=30) as response:
        body = response.read()
        check("%s is served from S3" % page, response.status == 200 and len(body) > 500, "%d bytes" % len(body))

sys.exit(0 if all(results) else 1)
