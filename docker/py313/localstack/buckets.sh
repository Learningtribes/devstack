#!/bin/bash
# LocalStack ready.d hook — create the buckets every module shares.
#
# Mounted at /etc/localstack/init/ready.d/01-buckets.sh, which LocalStack runs once the S3
# service answers. Buckets are namespaced by module so two modules cannot overwrite or delete
# each other's objects:
#
#   veda-*      edx-video-pipeline (VEDA): uploads, hotstore, deliverables, images, transcripts
#   platform-*  platform video ingest
#   certs       edx-certificates PDFs, and the verification artefacts beside them
#
# `mb` with the exists-check keeps this idempotent: restarting the container re-runs the hook and
# must not fail on buckets that are already there.
set -euo pipefail

buckets=(
  # VEDA
  veda-upload
  veda-hotstore
  veda-deliverable
  veda-images
  veda-transcripts
  # platform video ingest
  platform-videos
  # certificates
  certs
)

for bucket in "${buckets[@]}"; do
  if awslocal s3api head-bucket --bucket "${bucket}" 2>/dev/null; then
    echo "bucket ${bucket} already present"
  else
    awslocal s3 mb "s3://${bucket}"
    echo "bucket ${bucket} created"
  fi
done

# Studio uploads PUT straight to the presigned URL from the browser, so the bucket must answer
# CORS preflights for the Studio and LMS origins. Re-applied on every start, like the buckets.
awslocal s3api put-bucket-cors --bucket platform-videos --cors-configuration '{
  "CORSRules": [{
    "AllowedOrigins": ["http://localhost:18010", "http://127.0.0.1:18010", "http://localhost:18000", "http://127.0.0.1:18000"],
    "AllowedMethods": ["PUT", "GET", "HEAD"],
    "AllowedHeaders": ["*"],
    "ExposeHeaders": ["ETag"],
    "MaxAgeSeconds": 3000
  }]
}'

echo "localstack buckets ready:"
awslocal s3 ls
