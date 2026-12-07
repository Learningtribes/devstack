"""Prove the certificate code path reaches LocalStack, not just boto3 in general.

The point of this probe is that it goes through `gen_cert.CertificateGen`, the same class the agent
uses, rather than calling boto3 directly. It sets `S3_UPLOAD=True`, `COPY_TO_WEB_ROOT=False` and
`CERT_AWS_ENDPOINT=http://localstack:4566` for the duration, renders one certificate, and then
looks for the object in the bucket with an independent client.

If the object is there, the upload really travelled the certificate code path: `_s3_client()` built
from settings, `head_bucket`, `upload_file` with `ExtraArgs={'ACL': 'public-read'}`.

The settings are mutated in-process only. The container's env.json is not edited, so the devstack
keeps `S3_UPLOAD=False` and the web-root path for everything else.
"""
import glob
import os
import sys

sys.path.insert(0, "/edx/app/certs/certificates")

import boto3  # noqa: E402
from botocore.client import Config  # noqa: E402

import settings  # noqa: E402

ENDPOINT = "http://localstack:4566"
BUCKET = os.environ.get("PROBE_BUCKET", "certs")
COURSE = "course-v1:LocalStack+probe+run"
USERNAME = "localstack-probe"

print("CERT_AWS_ENDPOINT before:", getattr(settings, "CERT_AWS_ENDPOINT", "<absent>"))

# --- switch the agent to S3-on-LocalStack for this process only ---
settings.CERT_AWS_ENDPOINT = ENDPOINT
settings.CERT_AWS_ID = "test"
settings.CERT_AWS_KEY = "test"
settings.CERT_AWS_REGION = "us-east-1"
settings.S3_UPLOAD = True
settings.COPY_TO_WEB_ROOT = False
settings.CERT_BUCKET = BUCKET

import gen_cert  # noqa: E402

# gen_cert reads CERT_BUCKET at import time into the module-level BUCKET, so point it at the
# settings value after import rather than before.
gen_cert.BUCKET = BUCKET

print("endpoint     :", ENDPOINT)
print("bucket       :", gen_cert.BUCKET)
print("S3_UPLOAD    :", settings.S3_UPLOAD)
print()

cert = gen_cert.CertificateGen(
    COURSE, None, aws_id="test", aws_key="test", long_course="LocalStack Probe Course",
)
download_uuid, verify_uuid, download_url, _png = cert.create_and_upload(
    name="LocalStack Probe",
    username=USERNAME,
    employee_id="0",
    upload=True,
    copy_to_webroot=False,
    issued_date="May 20, 2024",
    completion_date="May 20, 2024",
    json_date={"year": "2024", "month": "May", "day": "20"},
    score=1.0,
)

print("download_uuid:", download_uuid)
print("verify_uuid  :", verify_uuid)
print("download_url :", download_url)
print()

# --- check the bucket with a client independent of the one gen_cert built ---
client = boto3.client(
    "s3", endpoint_url=ENDPOINT, aws_access_key_id="test",
    aws_secret_access_key="test", region_name="us-east-1",
    config=Config(signature_version="s3v4", request_checksum_calculation="when_required"),
)

prefix = "downloads/%s/" % download_uuid
listed = client.list_objects_v2(Bucket=BUCKET, Prefix=prefix)
keys = [o["Key"] for o in listed.get("Contents", [])]
sizes = {o["Key"]: o["Size"] for o in listed.get("Contents", [])}
print("objects under %s:" % prefix)
for key in keys:
    print("   %-70s %d bytes" % (key, sizes[key]))

ACL_OK = False
if keys:
    acl = client.get_object_acl(Bucket=BUCKET, Key=keys[0])
    ACL_OK = any("AllUsers" in str(g.get("Granted", g.get("Grantee", {}))) for g in acl["Grants"])

VERIFY_PREFIX = "cert/%s/" % verify_uuid
verify_listed = client.list_objects_v2(Bucket=BUCKET, Prefix=VERIFY_PREFIX)
verify_keys = [o["Key"] for o in verify_listed.get("Contents", [])]
print()
print("objects under %s:" % VERIFY_PREFIX)
for key in verify_keys:
    print("   ", key)

results = [
    ("the PDF reached the bucket", bool(keys)),
    ("the object is public-read", ACL_OK),
    ("verification artefacts reached the bucket", bool(verify_keys)),
]

print()
print("=" * 84)
failed = 0
for name, ok in results:
    print("%-56s %s" % (name, "PASS" if ok else "FAIL"))
    failed += 0 if ok else 1
print("passed %d / %d" % (len(results) - failed, len(results)))
print("=" * 84)

# --- clean up the objects this probe put in the shared bucket ---
for key in keys + verify_keys:
    client.delete_object(Bucket=BUCKET, Key=key)
print("cleaned up", len(keys) + len(verify_keys), "object(s)")

sys.exit(1 if failed else 0)
