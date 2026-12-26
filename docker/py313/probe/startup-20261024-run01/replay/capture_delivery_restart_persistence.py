"""Rebaseline delivery state, restart the runtime, verify Mongo/GridFS/SCORM unchanged."""
import argparse
import re
import sys
from pathlib import Path

from core import capture, docker_exec, load_config, ownership
import restart as restart_module

RUNTIME_PYTHON = '/edx/app/edxapp/venvs/edxapp/bin/python'


def main():
    parser = argparse.ArgumentParser(__doc__)
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--label-prefix', required=True, help='e.g. dec25-delivery-restart')
    parser.add_argument('--heartbeat-timeout', type=int, default=300)
    args = parser.parse_args()
    if not re.fullmatch(r'[a-zA-Z0-9_-]+', args.label_prefix):
        raise SystemExit('Invalid label prefix')
    config = load_config(args.config)
    ownership(config)
    failures = []
    snapshot_label = args.label_prefix + '-snapshot'
    cmd = docker_exec(
        config,
        RUNTIME_PYTHON,
        '-u',
        '/startup/snapshot_delivery_before_restart.py',
        settings='startup_lms',
        extra_env={'BRINGUP_DELIVERY_BASELINE_REPLACE': '1'},
    )
    if capture(config, snapshot_label, cmd, show_output=False):
        failures.append(snapshot_label)
    else:
        try:
            restart_module.restart(config, args.heartbeat_timeout)
        except SystemExit as exc:
            failures.append('restart(rc={})'.format(exc.code))
        else:
            verify_label = args.label_prefix + '-verify'
            verify_cmd = docker_exec(
                config,
                RUNTIME_PYTHON,
                '-u',
                '/startup/verify_delivery_after_restart.py',
                settings='startup_lms',
            )
            if capture(config, verify_label, verify_cmd, show_output=False):
                failures.append(verify_label)
    if failures:
        raise SystemExit('FAIL: ' + ', '.join(failures))
    print('PASS delivery restart persistence', args.label_prefix)


if __name__ == '__main__':
    main()