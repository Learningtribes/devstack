"""Attach the shared py313.localstack container to a replay run network for S3 probes."""
import argparse
import json
import subprocess
import sys

from core import LOCALSTACK_CONTAINER, load_config, ownership


def attached(network):
    result = subprocess.run(
        ['docker', 'inspect', LOCALSTACK_CONTAINER, '--format', '{{json .NetworkSettings.Networks}}'],
        capture_output=True,
        text=True,
    )
    if result.returncode:
        raise SystemExit('LocalStack container %s not found' % LOCALSTACK_CONTAINER)
    networks = json.loads(result.stdout or '{}')
    return network in networks


def main():
    parser = argparse.ArgumentParser(__doc__)
    parser.add_argument('--config', required=True)
    args = parser.parse_args()
    config = load_config(args.config)
    ownership(config)
    network = config['network']
    if attached(network):
        print('PASS LocalStack already on', network)
        return
    result = subprocess.run(['docker', 'network', 'connect', network, LOCALSTACK_CONTAINER],
                            capture_output=True, text=True)
    if result.returncode:
        raise SystemExit(result.stderr or result.stdout or 'network connect failed')
    print('PASS attached', LOCALSTACK_CONTAINER, 'to', network)


if __name__ == '__main__':
    main()