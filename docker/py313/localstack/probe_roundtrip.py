"""Round-trip S3 against the shared LocalStack from inside the runtime container.

Run this with the interpreter certs and the platform share, from a container attached to the
devstack network, with `AWS_ENDPOINT_URL_S3=http://localstack:4566`.

It covers the operations the two consumers actually perform:

  * certificates (`gen_cert.py`) use `head_bucket`, `upload_file` with an ACL, `head_object`,
    `download_file`
  * VEDA additionally uses presigned URLs and multipart

The point of running it inside a container rather than on the host is that it exercises the
endpoint the containers will really use (`localstack:4566`) and the DNS alias that makes it
resolvable, not the host port.
"""
import io
import os
import sys

import boto3
from botocore.client import Config
from botocore.exceptions import ClientError

ENDPOINT = os.environ.get("AWS_ENDPOINT_URL_S3", "http://localstack:4566")
BUCKET = os.environ.get("PROBE_BUCKET", "certs")
KEY = "probe/localstack-roundtrip.txt"
PAYLOAD = b"localstack round trip from the runtime container\n" * 64

RESULTS = []


def record(name, ok, detail=""):
    RESULTS.append((name, ok, detail))
    print("%-56s %s  %s" % (name, "PASS" if ok else "FAIL", detail))


client = boto3.client(
    "s3",
    endpoint_url=ENDPOINT,
    aws_access_key_id=os.environ.get("AWS_ACCESS_KEY_ID", "test"),
    aws_secret_access_key=os.environ.get("AWS_SECRET_ACCESS_KEY", "test"),
    region_name=os.environ.get("AWS_DEFAULT_REGION", "us-east-1"),
    config=Config(signature_version="s3v4"),
)

print("endpoint:", ENDPOINT)
print("bucket  :", BUCKET)
print("=" * 84)

# 1. list buckets — the shared instance must already hold every module's namespace
try:
    names = [b["Name"] for b in client.list_buckets()["Buckets"]]
    record("list_buckets sees the shared buckets", BUCKET in names, "%d buckets" % len(names))
    print("      ", sorted(names))
except Exception as exc:  # noqa: BLE001
    record("list_buckets sees the shared buckets", False, repr(exc)[:90])

# 2. head_bucket — what gen_cert.py does before any upload
try:
    client.head_bucket(Bucket=BUCKET)
    record("head_bucket on an existing bucket", True, BUCKET)
except Exception as exc:  # noqa: BLE001
    record("head_bucket on an existing bucket", False, repr(exc)[:90])

# 3. head_bucket on a missing bucket must raise — the fail-fast the agent relies on
try:
    client.head_bucket(Bucket="definitely-not-created-here")
    record("head_bucket on a missing bucket raises", False, "did not raise")
except ClientError:
    record("head_bucket on a missing bucket raises", True, "ClientError")

# 4. upload with the ACL the certificate path uses
try:
    client.put_object(Bucket=BUCKET, Key=KEY, Body=PAYLOAD, ACL="public-read")
    record("upload an object", True, "%d bytes" % len(PAYLOAD))
except Exception as exc:  # noqa: BLE001
    record("upload an object", False, repr(exc)[:90])

# 5. the ACL was recorded
try:
    grants = client.get_object_acl(Bucket=BUCKET, Key=KEY)["Grants"]
    public = any("AllUsers" in str(g.get("Grantee", {})) for g in grants)
    record("the object is public-read", public, str([g["Permission"] for g in grants]))
except Exception as exc:  # noqa: BLE001
    record("the object is public-read", False, repr(exc)[:90])

# 6. list with a prefix
try:
    listed = client.list_objects_v2(Bucket=BUCKET, Prefix="probe/")
    record("list_objects_v2 finds it", listed.get("KeyCount", 0) >= 1,
           "KeyCount=%s" % listed.get("KeyCount"))
except Exception as exc:  # noqa: BLE001
    record("list_objects_v2 finds it", False, repr(exc)[:90])

# 7. download and compare bytes
try:
    buffer = io.BytesIO()
    client.download_fileobj(BUCKET, KEY, buffer)
    same = buffer.getvalue() == PAYLOAD
    record("download returns the same bytes", same, "%d bytes" % len(buffer.getvalue()))
except Exception as exc:  # noqa: BLE001
    record("download returns the same bytes", False, repr(exc)[:90])

# 8. presigned URL — VEDA uses these to hand objects to workers
try:
    url = client.generate_presigned_url(
        "get_object", Params={"Bucket": BUCKET, "Key": KEY}, ExpiresIn=300)
    record("generate_presigned_url", "X-Amz-Signature" in url, url.split("?")[0][:70])
except Exception as exc:  # noqa: BLE001
    record("generate_presigned_url", False, repr(exc)[:90])

# 9. multipart — VEDA uploads video chunks this way
try:
    upload = client.create_multipart_upload(Bucket=BUCKET, Key="probe/multipart.bin")
    part = client.upload_part(
        Bucket=BUCKET, Key="probe/multipart.bin", PartNumber=1,
        UploadId=upload["UploadId"], Body=b"x" * (5 * 1024 * 1024))
    client.complete_multipart_upload(
        Bucket=BUCKET, Key="probe/multipart.bin", UploadId=upload["UploadId"],
        MultipartUpload={"Parts": [{"ETag": part["ETag"], "PartNumber": 1}]})
    record("multipart upload", True, "5 MiB part")
except Exception as exc:  # noqa: BLE001
    record("multipart upload", False, repr(exc)[:90])

# 10. delete both objects and confirm they are gone
try:
    client.delete_object(Bucket=BUCKET, Key=KEY)
    client.delete_object(Bucket=BUCKET, Key="probe/multipart.bin")
    remaining = client.list_objects_v2(Bucket=BUCKET, Prefix="probe/").get("KeyCount", 0)
    record("delete removes the objects", remaining == 0, "remaining=%d" % remaining)
except Exception as exc:  # noqa: BLE001
    record("delete removes the objects", False, repr(exc)[:90])

print()
print("=" * 84)
failed = [r for r in RESULTS if not r[1]]
print("passed %d / %d" % (len(RESULTS) - len(failed), len(RESULTS)))
for name, _ok, detail in failed:
    print("  FAILED:", name, detail)
print("=" * 84)
sys.exit(1 if failed else 0)
