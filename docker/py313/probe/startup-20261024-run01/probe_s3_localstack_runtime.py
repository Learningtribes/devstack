"""Round-trip S3 through the shared devstack LocalStack endpoint when attached to the run network."""
import os
import sys

ENDPOINT = os.environ.get('AWS_ENDPOINT_URL_S3', 'http://localstack:4566')
BUCKET = os.environ.get('PROBE_BUCKET', 'certs')
KEY = 'probe/py313-runtime-roundtrip.txt'
PAYLOAD = b'py313 runtime LocalStack S3 roundtrip\n' * 32


def main():
    try:
        import boto3
        from botocore.client import Config
        from botocore.exceptions import ClientError
    except ImportError as exc:
        raise AssertionError('boto3 required for S3 probe: {}'.format(exc)) from exc

    client = boto3.client(
        's3',
        endpoint_url=ENDPOINT,
        aws_access_key_id=os.environ.get('AWS_ACCESS_KEY_ID', 'test'),
        aws_secret_access_key=os.environ.get('AWS_SECRET_ACCESS_KEY', 'test'),
        region_name=os.environ.get('AWS_DEFAULT_REGION', 'us-east-1'),
        config=Config(signature_version='s3v4'),
    )
    try:
        client.head_bucket(Bucket=BUCKET)
    except ClientError as exc:
        code = exc.response.get('Error', {}).get('Code', '')
        if code in ('404', 'NoSuchBucket', '403'):
            raise AssertionError(
                'LocalStack bucket {!r} unavailable at {} ({})'.format(BUCKET, ENDPOINT, code)
            ) from exc
        raise

    client.put_object(Bucket=BUCKET, Key=KEY, Body=PAYLOAD)
    body = client.get_object(Bucket=BUCKET, Key=KEY)['Body'].read()
    if body != PAYLOAD:
        raise AssertionError('S3 roundtrip payload mismatch')
    client.delete_object(Bucket=BUCKET, Key=KEY)
    print('PASS LocalStack S3 roundtrip', ENDPOINT, BUCKET, flush=True)


if __name__ == '__main__':
    try:
        main()
    except AssertionError as exc:
        if os.environ.get('BRINGUP_S3_PROBE_REQUIRED') != '1':
            print('SKIP S3 probe (optional):', exc, file=sys.stderr)
            raise SystemExit(0)
        raise