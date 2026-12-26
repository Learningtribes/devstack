"""Capture HTTP smoke and runtime acceptance probes into evidence_dir.

Each check uses a unique label ``<prefix>-<name>``; reruns need a new prefix.
"""
import argparse
import re
import subprocess
import sys
from pathlib import Path

from core import docker_exec, load_config, capture, ownership
from http_client import run_root

HERE = Path(__file__).resolve().parent
RUNTIME_PYTHON = '/edx/app/edxapp/venvs/edxapp/bin/python'

RUNTIME_PROBES = (
    ('milestone-seed', '/startup/seed_milestone_relationship_types.py', 'startup_lms'),
    ('manage-commands', '/startup/probe_manage_commands_runtime.py', 'startup_lms'),
    (
        'delivery-rebaseline',
        '/startup/snapshot_delivery_before_restart.py',
        'startup_lms',
        {'BRINGUP_DELIVERY_BASELINE_REPLACE': '1'},
    ),
    ('delivery-verify', '/startup/verify_delivery_after_restart.py', 'startup_lms'),
    ('completion-signals', '/startup/probe_completion_signals_runtime.py', 'startup_lms'),
    ('celery-routing', '/startup/probe_celery_routing_runtime.py', 'startup_lms'),
    ('celery-retry', '/startup/probe_celery_retry_runtime.py', 'startup_lms'),
    ('worker-grades', '/startup/probe_worker_grades_runtime.py', 'startup_lms'),
    (
        's3-localstack',
        '/startup/probe_s3_localstack_runtime.py',
        'startup_lms',
        {'AWS_ENDPOINT_URL_S3': 'http://localstack:4566', 'AWS_ACCESS_KEY_ID': 'test', 'AWS_SECRET_ACCESS_KEY': 'test'},
    ),
    ('scorm-socket', '/startup/test_scorm_socket_runtime.py', 'startup_cms'),
    ('content-assets', '/startup/probe_content_assets.py', 'startup_cms'),
    ('file-storage', '/startup/test_file_storage_runtime.py', 'startup_lms'),
)


def main():
    parser = argparse.ArgumentParser(__doc__)
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--label-prefix', required=True, help='e.g. dec25-gate3')
    parser.add_argument('--skip-smoke', action='store_true')
    args = parser.parse_args()
    if not re.fullmatch(r'[a-zA-Z0-9_-]+', args.label_prefix):
        raise SystemExit('Invalid label prefix')
    config = load_config(args.config)
    ownership(config)
    failures = []
    if not args.skip_smoke:
        label = args.label_prefix + '-smoke'
        (run_root(config) / 'smoke-result.json').unlink(missing_ok=True)
        cmd = [sys.executable, '-B', str(HERE / 'smoke_http.py'), '--config', str(args.config), 'smoke']
        rc = capture(config, label, cmd, show_output=False)
        if rc:
            failures.append(label)
    for probe in RUNTIME_PROBES:
        name, script, settings = probe[:3]
        extra_env = probe[3] if len(probe) > 3 else None
        label = args.label_prefix + '-' + name
        cmd = docker_exec(config, RUNTIME_PYTHON, '-u', script, settings=settings, extra_env=extra_env)
        rc = capture(config, label, cmd, show_output=False)
        if rc:
            failures.append(label)
    if failures:
        raise SystemExit('FAIL probes: ' + ', '.join(failures))
    print('PASS post-acceptance capture', args.label_prefix)


if __name__ == '__main__':
    main()