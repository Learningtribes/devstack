"""Copy current Devstack startup probes into a long-lived runtime container's /startup."""
import argparse
import subprocess
import sys
from pathlib import Path

from core import STARTUP_REL, load_config, ownership

PROBE_GLOB = (
    'probe_*.py',
    'test_delivery_persistence_runtime.py',
    'snapshot_delivery_before_restart.py',
    'verify_delivery_after_restart.py',
    'seed_milestone_relationship_types.py',
)


def main():
    parser = argparse.ArgumentParser(__doc__)
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    config = load_config(args.config)
    ownership(config)
    startup = Path(config['devstack_repo']) / 'docker/py313/probe/startup-20261024-run01'
    if not startup.is_dir():
        startup = Path(__file__).resolve().parents[1]
    copied = []
    for pattern in PROBE_GLOB:
        for path in sorted(startup.glob(pattern)):
            dest = f"{config['runtime_container']}:/startup/{path.name}"
            copied.append((path, dest))
    if args.dry_run:
        for path, dest in copied:
            print(path, '->', dest)
        return
    for path, dest in copied:
        subprocess.run(['docker', 'cp', str(path), dest], check=True)
    print('PASS synced', len(copied), 'files to', config['runtime_container'], '/startup')


if __name__ == '__main__':
    try:
        main()
    except subprocess.CalledProcessError:
        raise SystemExit(1)