"""Report container states, published ports and heartbeat codes of one run. Read-only."""
import argparse
import json
from pathlib import Path
import subprocess

from core import (SERVICES, certs_enabled, certs_url, discovery_enabled, discovery_url, load_config,
                  xqueue_enabled, xqueue_url)
from http_client import base_urls, heartbeat
import certs
import discovery
import xqueue


def container_names(config):
    return [config['runtime_container'], *(config['services'][name]['container'] for name in SERVICES)]


def inspect_container(name):
    result = subprocess.run(['docker', 'inspect', '--type', 'container', '--format',
                             '{"state":{{json .State.Status}},"health":{{json .State.Health}},'
                             '"ports":{{json .NetworkSettings.Ports}}}', name], capture_output=True, text=True)
    if result.returncode:
        return None
    return json.loads(result.stdout)


def published(ports):
    return ', '.join(sorted('%s:%s->%s' % (binding['HostIp'], binding['HostPort'], port)
                            for port, bindings in (ports or {}).items() for binding in bindings or []))


def collect(config):
    rows = []
    for name in container_names(config):
        info = inspect_container(name)
        rows.append({'name': name, 'state': info['state'] if info else 'absent',
                     'health': ((info['health'] or {}).get('Status') if info else None),
                     'ports': published(info['ports']) if info else ''})
    if discovery_enabled(config):
        row, _ = discovery.status(config)
        rows.append({'name': row['name'], 'state': row['state'], 'health': None, 'ports': row['ports']})
    if xqueue_enabled(config):
        row, _ = xqueue.status(config)
        # XQueue has no /health/ endpoint, so the harness records no health status for it.
        rows.append({'name': row['name'], 'state': row['state'], 'health': None, 'ports': row['ports']})
    if certs_enabled(config):
        row, _ = certs.status(config)
        rows.append({'name': row['name'], 'state': row['state'], 'health': 'agent=' + row['agent'],
                     'ports': row['ports']})
    heartbeats = {system: heartbeat(url) for system, url in base_urls(config).items()}
    if discovery_enabled(config):
        heartbeats['discovery'] = discovery.http_status(discovery_url(config))
    if xqueue_enabled(config):
        heartbeats['xqueue'] = xqueue.http_status(xqueue_url(config))
    if certs_enabled(config):
        heartbeats['certs'] = certs.http_status(certs_url(config) + '/')
    return rows, heartbeats


def healthy(rows, heartbeats):
    return all(row['state'] == 'running' for row in rows) and all(code == 200 for code in heartbeats.values())


def main():
    parser = argparse.ArgumentParser(__doc__)
    parser.add_argument('--config', required=True, type=Path)
    args = parser.parse_args()
    config = load_config(args.config)
    rows, heartbeats = collect(config)
    for row in rows:
        print('%-36s %-8s %-10s %s' % (row['name'], row['state'], row['health'] or '-', row['ports'] or '-'))
    urls = base_urls(config)
    for system in ('lms', 'cms'):
        print('%s %s/heartbeat -> %s' % (system.upper(), urls[system], heartbeats[system]))
    if discovery_enabled(config):
        print('DISCOVERY %s/health/ -> %s' % (discovery_url(config), heartbeats['discovery']))
    if xqueue_enabled(config):
        print('XQUEUE %s/xqueue/status/ -> %s' % (xqueue_url(config), heartbeats['xqueue']))
    if certs_enabled(config):
        print('CERTS  %s/ -> %s' % (certs_url(config), heartbeats['certs']))
    raise SystemExit(0 if healthy(rows, heartbeats) else 1)


if __name__ == '__main__':
    main()
