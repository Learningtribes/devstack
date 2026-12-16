"""Verify that the LocalStack image in the compose file matches a reviewed digest.

The replay contract pins every service it manages to an OCI image index and rejects a mismatch
between the compose file and a lock file. LocalStack cannot join that contract (it publishes a
Docker manifest list, and a run-scoped name would defeat the point of a shared endpoint), so this
script supplies the same discipline outside it:

  * the compose file must reference the image by digest, not by a floating tag
  * the digest must equal the one recorded here, which was resolved with
    `docker buildx imagetools inspect localstack/localstack:3.8`
  * the per-platform manifest digests must still be published under that index

It reads the compose file as text rather than with a YAML parser, because the compose files in this
repository are plain and the check should run with the stdlib only.

Exit codes: 0 when everything agrees, 1 on any mismatch or when the registry cannot be reached.
"""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
COMPOSE = HERE / "docker-compose.yml"

# Resolved 2026-12-07 with `docker buildx imagetools inspect localstack/localstack:3.8`.
# Same command the replay contract records as its verification step.
EXPECTED = {
    "source_tag": "localstack/localstack:3.8",
    "index_digest": "sha256:b279c01f4cfb8f985a482e4014cabc1e2697b9d7a6c8c8db2e40f4d9f93687c7",
    "media_type": "application/vnd.docker.distribution.manifest.list.v2+json",
    "platform_manifests": {
        "linux/amd64": "sha256:fc9a03f14f4668f5d874eadb77e5da5461ce735e2ce86b77b0056606c0677dba",
        "linux/arm64": "sha256:bd3800b7f9da5903d052f109bb315a874f66c6d86d8615f67c2b6f0824f41b21",
    },
}

IMAGE_RE = re.compile(r"^\s*image:\s*(\S+)\s*$", re.MULTILINE)


def compose_image():
    """Return the image reference the compose file names, or None if it is absent."""
    match = IMAGE_RE.search(COMPOSE.read_text(encoding="utf-8"))
    return match.group(1) if match else None


def check_reference(image):
    """The reference must carry a digest and must agree with EXPECTED."""
    if image is None:
        return "compose file has no image: line"
    if "@sha256:" not in image:
        return "image is not pinned by digest: %s" % image
    expected = EXPECTED["source_tag"] + "@" + EXPECTED["index_digest"]
    if image != expected:
        return "image digest differs from the reviewed value:\n  compose: %s\n  expected: %s" % (
            image, expected)
    return None


def registry_report(source_tag):
    """Ask the registry what the tag resolves to, so the lock cannot go stale silently."""
    try:
        result = subprocess.run(
            ["docker", "buildx", "imagetools", "inspect", source_tag],
            capture_output=True, text=True, timeout=180, check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return None, "could not run docker buildx imagetools: %s" % exc
    if result.returncode != 0:
        return None, "docker buildx imagetools failed: %s" % result.stderr.strip()[:200]
    return result.stdout, None


def check_registry(text):
    """Confirm the live index digest, media type and platform manifests match EXPECTED."""
    problems = []
    if EXPECTED["index_digest"] not in text:
        problems.append("live index digest does not contain the reviewed digest")
    if EXPECTED["media_type"] not in text:
        problems.append("live media type is not %s" % EXPECTED["media_type"])
    for platform, digest in EXPECTED["platform_manifests"].items():
        if digest not in text:
            problems.append("live manifest for %s is not %s" % (platform, digest))
        if platform not in text:
            problems.append("live index has no %s manifest" % platform)
    return problems


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true",
                        help="only compare the compose file with the recorded digest")
    parser.add_argument("--json", action="store_true", help="emit the finding as JSON")
    args = parser.parse_args()

    findings = []
    image = compose_image()
    problem = check_reference(image)
    if problem:
        findings.append(problem)

    if not args.offline:
        text, error = registry_report(EXPECTED["source_tag"])
        if error:
            findings.append(error)
        else:
            findings.extend(check_registry(text))

    payload = {
        "compose_image": image,
        "expected": EXPECTED,
        "findings": findings,
        "ok": not findings,
    }
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print("compose image:", image)
        print("expected     :", EXPECTED["source_tag"] + "@" + EXPECTED["index_digest"])
        if findings:
            print()
            for item in findings:
                print("FINDING:", item)
        else:
            print()
            print("OK: the compose file matches the reviewed digest"
                  + ("" if args.offline else " and the registry still publishes it"))
    return 0 if not findings else 1


if __name__ == "__main__":
    sys.exit(main())
