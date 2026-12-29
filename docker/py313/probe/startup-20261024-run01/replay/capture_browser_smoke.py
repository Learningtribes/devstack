"""Capture a minimal Playwright LMS/Studio login smoke for a replay run."""
import argparse
import os
import re
import sys
from pathlib import Path

from core import capture, load_config, ownership
from http_client import base_urls

HERE = Path(__file__).resolve().parent
SMOKE_SCRIPT = HERE / 'browser_smoke' / 'minimal_smoke.js'
DEFAULT_E2E_NODE_MODULES = (
    Path.home() / 'workspace' / 'hawthorn' / 'py313-runs' / 'e2e-browser' / 'node_modules'
)


def node_modules_root():
    override = os.environ.get('E2E_BROWSER_NODE_MODULES')
    if override:
        return Path(override)
    return DEFAULT_E2E_NODE_MODULES


def main():
    parser = argparse.ArgumentParser(__doc__)
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--label', required=True)
    args = parser.parse_args()
    if not re.fullmatch(r'[a-zA-Z0-9_-]+', args.label):
        raise SystemExit('Invalid label')
    config = load_config(args.config)
    ownership(config)
    modules = node_modules_root()
    if not (modules / 'playwright-core').is_dir():
        raise SystemExit(
            'playwright-core not found under {}; set E2E_BROWSER_NODE_MODULES'.format(modules)
        )
    urls = base_urls(config)
    env = dict(os.environ)
    env['NODE_PATH'] = str(modules)
    cmd = [
        'node',
        str(SMOKE_SCRIPT),
        config['credentials_file'],
        urls['cms'],
        urls['lms'],
    ]
    rc = capture(config, args.label, cmd, show_output=False, extra_env={'NODE_PATH': str(modules)})
    raise SystemExit(rc)


if __name__ == '__main__':
    main()