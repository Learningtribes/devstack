"""Explicit, local-only replay contract and evidence capture. No run defaults."""
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import time
import datetime

STARTUP_REL = Path('docker/py313/probe/startup-20261024-run01')
SERVICES = ('mysql', 'mongo', 'rabbitmq', 'elasticsearch', 'memcached', 'valkey')
IMAGE_LOCK_PATH = Path(__file__).with_name('infrastructure-images.lock.json')
RUNTIME_LOCK_PATH = Path(__file__).with_name('runtime-image.lock.json')
IMAGE_INDEX_MEDIA_TYPE = 'application/vnd.oci.image.index.v1+json'
IMAGE_DIGEST_RE = re.compile(r'sha256:[0-9a-f]{64}')
RUNTIME_REPOSITORY = 'ltdps/edxapp'
# Local-devstack superuser overrides; the only host BRINGUP_* values that reach the runtime.
DEV_SUPERUSER_KEYS = ('BRINGUP_DEV_SUPERUSER_USERNAME', 'BRINGUP_DEV_SUPERUSER_EMAIL', 'BRINGUP_DEV_SUPERUSER_PASSWORD')
RUNTIME_PULL_BACKOFF = (5, 15, 30, 60)
IMAGE_REFERENCE_RE = re.compile(r'(?P<repository>[a-z0-9][a-z0-9._:/-]*)@(?P<digest>sha256:[0-9a-f]{64})')
IMAGE_TAG_RE = re.compile(r'[a-z0-9][a-z0-9._/-]*:[A-Za-z0-9_][A-Za-z0-9_.-]*')
SECRET_KEYS = {'BRINGUP_MYSQL_ROOT_PASSWORD', 'BRINGUP_MYSQL_PASSWORD', 'BRINGUP_MONGO_PASSWORD',
               'BRINGUP_RABBITMQ_PASSWORD', 'BRINGUP_STARTUP_SECRET_KEY', 'BRINGUP_STARTUP_XQUEUE_PASSWORD'}
# The application layout (Platform ci/py313/layout.py, path contract v2): code, venv and bring-up state of a run live
# below one root. Every run uses the default; fresh_preflight refuses a Platform that defines another default.
APP_ROOT = '/edx/app/edxapp'
APP_SOURCE = APP_ROOT + '/edx-platform'
APP_PYTHON = APP_ROOT + '/venvs/edxapp/bin/python'
APP_STATE = APP_ROOT + '/py313'
# Container-internal ports of the run's LMS/CMS. The host sees them through the loopback mappings in
# `run.py create`; other containers on the run network address them directly.
APP_LMS_PORT = 18000
APP_CMS_PORT = 18010
LAYOUT_DEFAULT_RE = re.compile(r"^DEFAULT_APP_ROOT = '([^']+)'$", re.MULTILINE)
# Where a live run mounts the host Platform checkout. Processes never use this path: the install-time
# copy at APP_SOURCE is replaced by a symlink to it, because the Platform-owned lock registers
# every editable install (Open_edX, xmodule, capa, ...) under APP_SOURCE.
LIVE_PLATFORM_MOUNT = '/workspace/platform'
PLATFORM_MOUNTS = ('snapshot', 'live')
# A development run may bind-mount a host theme checkout; the theme directory name is fixed by the site themes
# (`seed_themes.py` assigns `hawthorn`). The theme is no longer packaged: every run needs `theme_repo`, whose checkout is
# used as is (not verified against `theme_commit`, which is only recorded).
LIVE_THEME_ROOT = '/workspace/themes'
LIVE_THEME_MOUNT = LIVE_THEME_ROOT + '/hawthorn'
# Optional course-discovery sidecar. It reuses this run's MySQL and memcached (one database inside the shared
# server, exactly like upstream devstack) and adds a single runtime container, so enabling it costs one container
# rather than three. Naming is derived from run_id so every derived resource keeps the run prefix.
DISCOVERY_DEFAULT_PORT = 18381
DISCOVERY_CONTAINER_SUFFIX = '-discovery'
DISCOVERY_VOLUME_SUFFIX = '-discovery-data'
# Mounted at /workspace so this repository is readable at a stable path inside the container.
DISCOVERY_MOUNT = '/workspace'
# Derived layout follows the same v2 path contract as the Platform (no retired root): code is bind-mounted,
# venv and bring-up state live under one app root that the run's volume owns.
DISCOVERY_APP_ROOT = '/edx/app/discovery'
DISCOVERY_VENV = DISCOVERY_APP_ROOT + '/venvs/discovery'
DISCOVERY_PYTHON = DISCOVERY_VENV + '/bin/python'
DISCOVERY_SETTINGS = 'course_discovery.settings.py313'
DISCOVERY_TEST_SETTINGS = 'course_discovery.settings.test'
DISCOVERY_LOCK = 'requirements/py313/local.txt'
# The lock carries `@COMPANIONS_DIR@` instead of an absolute path; `materialize-lock.py` resolves it
# against the mounted repository and writes the installable copy here.
DISCOVERY_COMPANIONS = 'ci/py313/companions/artifacts'
DISCOVERY_LOCK_OUTPUT = '/tmp/discovery-lock'
# Django's test runner refuses to reuse the application database and would create `test_<name>`,
# which the application user is not granted. Name the granted test database explicitly so a MySQL
# run never needs global CREATE (mirrors the Platform's BRINGUP_TEST_DATABASE_NAME).
DISCOVERY_TEST_DATABASE_SUFFIX = '_test'
# Network alias the Platform resolves (COURSE_CATALOG_API_URL = http://discovery:8000/api/v1/).
DISCOVERY_ALIAS = 'discovery'
# Secrets reach the container as a mounted 0600 env file that the entrypoint sources, so no password ever
# appears in a docker argv (same reasoning as the platform's name-only `docker exec -e KEY`).
DISCOVERY_ENV_MOUNT = '/private/discovery.env'
# Optional XQueue sidecar. XQueue is the HTTP front end the LMS posts certificate requests to, so the
# certificates pipeline cannot be exercised end to end without it. Like discovery it reuses this run's MySQL
# and adds a single container.
XQUEUE_DEFAULT_PORT = 18382
XQUEUE_CONTAINER_SUFFIX = '-xqueue'
XQUEUE_VOLUME_SUFFIX = '-xqueue-data'
XQUEUE_APP_ROOT = '/edx/app/xqueue'
# Same layout as the production role: the checkout sits *inside* the app root, so
# settings.py's `ENV_ROOT = REPO_PATH.parent` resolves to the app root and its log
# directory matches the one the image creates. Mounting elsewhere moves the log path.
XQUEUE_MOUNT = XQUEUE_APP_ROOT + '/xqueue'
XQUEUE_VENV = XQUEUE_APP_ROOT + '/venvs/xqueue'
XQUEUE_PYTHON = XQUEUE_VENV + '/bin/python'
XQUEUE_SETTINGS = 'xqueue.py313'
XQUEUE_TEST_SETTINGS = 'xqueue.test_settings'
XQUEUE_LOCK = 'requirements/py313/local.txt'
XQUEUE_TEST_LOCK = 'requirements/py313/test.txt'
XQUEUE_TEST_DATABASE_SUFFIX = '_test'
# Network alias the LMS posts submissions to. Upstream devstack names the container `xqueue`, so keeping
# the same alias means an LMS pointed at an existing devstack needs no change.
XQUEUE_ALIAS = 'xqueue'
# The port XQueue's runserver binds inside its own container; the published host port is separate.
XQUEUE_RUNSERVER_PORT = 8000
# The port the Platform's runserver binds inside the runtime container.
LMS_RUNSERVER_PORT = 18000
# The platform always builds an `https` callback when DEBUG is off, which is what production wants
# (nginx terminates TLS) and what the runserver cannot answer. A terminator inside the runtime
# container speaks TLS on this port and forwards to the plain-HTTP LMS, so the callback lands
# without changing the application's behaviour for the rest of the run.
LMS_TLS_PORT = 18443
# Copied in rather than read from the mounted replay: the run's export is a frozen snapshot taken at
# `prepare` time, so a run created before this file existed would not have it. Copying keeps the
# terminator available to any run age.
LMS_TLS_PROXY = '/tmp/py313-tls-proxy.py'
LMS_TLS_CERT_DIR = APP_STATE + '/tls'
XQUEUE_ENV_MOUNT = '/private/xqueue.env'
# The base settings module already writes to ENV_ROOT/log, i.e. this exact directory, and it
# lives in the venv volume so logs survive a container restart.
XQUEUE_LOG_DIR = XQUEUE_APP_ROOT + '/log'
# Pull queues this run accepts; `None` means the result is posted back to the submission's
# `lms_callback_url` instead of being fetched by an external grader. The production role
# declares exactly these (`XQUEUE_QUEUES` in the configuration repo), with `certificates` the
# one the LMS posts every generation request to (`CERT_QUEUE`).
XQUEUE_QUEUES = {'certificates': None, 'test-pull': None}
# Optional certificates-agent sidecar. This is the process that actually turns a queued request into a
# PDF: the LMS posts to XQueue, and nothing renders unless something pulls from that queue. Like the
# others it owns one container and reuses the run's network; it needs no database of its own, because
# every piece of state it cares about lives in XQueue and in the platform's certificate rows.
CERTS_DEFAULT_PORT = 18383
CERTS_CONTAINER_SUFFIX = '-certs'
CERTS_VOLUME_SUFFIX = '-certs-data'
CERTS_APP_ROOT = '/edx/app/certs'
# Same layout as the production role: the checkout sits *inside* the app root, because
# settings.py computes `ENV_ROOT = REPO_PATH.parent` and reads env.json/auth.json from there.
CERTS_MOUNT = CERTS_APP_ROOT + '/certificates'
CERTS_VENV = CERTS_APP_ROOT + '/venvs/certs'
CERTS_PYTHON = CERTS_VENV + '/bin/python'
CERTS_GPG_DIR = CERTS_APP_ROOT + '/gnupg'
CERTS_WEB_ROOT = CERTS_APP_ROOT + '/www-data'
CERTS_LOG_DIR = CERTS_APP_ROOT + '/log'
# The theme PDF template. Production reads it from the mounted theme (`COMPREHENSIVE_THEME_DIRS`), and
# this theme ships none, so the platform's own copy is the source: it is the file production falls back
# to as well. Mounted read-only at a stable path and named through CERT_TEMPLATE_DIR.
CERTS_TEMPLATE_SOURCE = 'lms/static/certificates'
CERTS_TEMPLATE_DIR = CERTS_APP_ROOT + '/certificate-templates'
CERTS_REQUIREMENTS = 'requirements.txt'
CERTS_TEST_REQUIREMENTS = 'test_requirements.txt'
# `copy_to_web_root` publishes to <CERT_WEB_ROOT>/downloads/<uuid>/<file> and the certificate's
# `download_url` is <CERT_DOWNLOAD_URL>/downloads/<uuid>/<file>, so serving the web root on this
# port makes the learner's download link resolve instead of pointing at a dead path.
CERTS_DOWNLOAD_PORT = 18080
CERTS_QUEUE_NAME = 'certificates'
# Optional VEDA video-pipeline sidecar. Unlike the single-container sidecars above, VEDA is a
# compose stack of its own (mysql, rabbitmq, veda-web, veda-encode, veda-ingest, veda-deliver)
# that mirrors the production topology, so replay/veda.py drives it through `docker compose`
# instead of `docker run`. Host ports are run-scoped: veda_port..veda_port+3.
VEDA_DEFAULT_PORT = 18400
VEDA_SERVICES = ('mysql', 'rabbitmq', 'web', 'encode', 'ingest', 'deliver')
# The shared LocalStack S3 endpoint (docker/py313/localstack). It is owned by its own compose project,
# not by a run: every module on the devstack network reaches it by the `localstack` alias, and the
# host reaches it on the published loopback port. Development only: nothing here is ever deployed, and
# the agent's own default (`CERT_AWS_ENDPOINT = None`) is the real AWS endpoint.
LOCALSTACK_CONTAINER = 'py313.localstack'
LOCALSTACK_ENDPOINT = 'http://localstack:4566'
LOCALSTACK_HOST_ENDPOINT = 'http://127.0.0.1:4566'
LOCALSTACK_REGION = 'us-east-1'
# LocalStack's documented default credential pair, not a secret.
LOCALSTACK_CREDENTIAL = 'test'
# Created by localstack/buckets.sh.
CERTS_BUCKET = 'certs'
# settings.py reads `ENV_ROOT/env.json` and `ENV_ROOT/auth.json` and nothing else, and ENV_ROOT is
# the app root, so the two files are mounted at those exact names rather than through a variable.
CERTS_ENV_PATH = CERTS_APP_ROOT + '/env.json'
CERTS_AUTH_PATH = CERTS_APP_ROOT + '/auth.json'
OPTIONAL = {'platform_mount', 'theme_repo', 'discovery_repo', 'discovery_image', 'discovery_port', 'discovery_database',
            'xqueue_repo', 'xqueue_image', 'xqueue_port', 'xqueue_database', 'xqueue_commit',
            'certs_repo', 'certs_image', 'certs_port', 'certs_key_id', 'certs_commit',
            'veda_repo', 'veda_commit', 'veda_port', 'veda_worker_repo'}
REQUIRED = {'run_id', 'evidence_dir', 'export_dir', 'platform_repo', 'platform_commit',
            'devstack_repo', 'devstack_commit', 'theme_commit', 'runtime_container', 'runtime_volume',
            'network', 'network_subnet', 'services', 'images', 'lms_port', 'cms_port', 'database', 'test_database', 'mongo_database',
            'cache_prefix', 'es_prefix', 'queue_prefix', 'course_key', 'secret_env', 'credentials_file', 'jwt_file'}


def fail(message):
    raise ValueError(message)


def normalize_host_mount_path(path):
    """Return a host path usable outside the container engine's mount namespace.

    Docker Desktop on macOS reports bind sources under `/host_mnt/...`. Podman Desktop
    and Linux report the real host path. Strip only that Desktop prefix so callers can
    `git -C` the live Platform/theme checkout regardless of engine.
    """
    text = str(path or '')
    if text.startswith('/host_mnt/'):
        return text[len('/host_mnt'):]
    return text


def probe_container_engine(*, runner=subprocess.run):
    """Verify the Docker CLI + Compose v2 talk to a usable engine; classify the backend.

    The replay keeps calling `docker` / `docker compose`. Podman Desktop is supported only
    through Docker compatibility (compatible socket + Compose). Returns a report suitable
    for preflight evidence; raises ValueError when the CLI or Compose is missing.
    """
    try:
        version = runner(['docker', 'version', '--format', '{{json .}}'], capture_output=True, text=True)
    except FileNotFoundError:
        fail('Docker CLI not found on PATH (install Docker Desktop, or Podman Desktop with Docker '
             'compatibility so the `docker` shim is available)')
    if version.returncode:
        detail = (version.stderr or version.stdout or '').strip() or 'docker version failed'
        fail('Docker CLI cannot reach a container engine (install Docker Desktop, or Podman '
             'Desktop with Docker compatibility enabled): ' + detail)
    try:
        payload = json.loads(version.stdout)
    except json.JSONDecodeError:
        fail('docker version did not return JSON; check DOCKER_HOST / Docker compatibility')
    server = payload.get('Server') or {}
    components = server.get('Components') or []
    engine_name = ''
    for component in components:
        if isinstance(component, dict) and component.get('Name') == 'Engine':
            details = component.get('Details') or {}
            engine_name = str(details.get('Name') or '')
            break
    platform_name = str(server.get('Platform', {}).get('Name') or '')
    # Podman's `docker version` JSON has no Platform/Components; `docker info` carries
    # buildahVersion / podman-machine-os. Docker Desktop still exposes Platform.Name.
    info_blob = ''
    try:
        info = runner(['docker', 'info', '--format', '{{json .}}'], capture_output=True, text=True)
        if info.returncode == 0:
            info_blob = info.stdout or ''
    except FileNotFoundError:
        info_blob = ''
    blob = ' '.join([engine_name, platform_name, json.dumps(server), info_blob]).lower()
    if 'podman' in blob or 'buildahversion' in blob:
        kind = 'podman'
    elif 'docker desktop' in blob or 'docker-desktop' in blob:
        kind = 'docker-desktop'
    elif server:
        kind = 'docker'
    else:
        kind = 'unknown'
    try:
        compose = runner(['docker', 'compose', 'version', '--short'], capture_output=True, text=True)
    except FileNotFoundError:
        fail('Docker CLI not found on PATH while checking Compose v2')
    if compose.returncode:
        detail = (compose.stderr or compose.stdout or '').strip() or 'docker compose version failed'
        fail('Compose v2 is required (`docker compose version`). On Podman Desktop enable the '
             'Compose extension / Docker compatibility: ' + detail)
    return {
        'kind': kind,
        'cli': 'docker',
        'server_platform': platform_name or None,
        'engine_name': engine_name or None,
        'compose_version': (compose.stdout or '').strip() or None,
        'notes': (
            'Podman Desktop: use a rootful machine, Docker-compatible socket, and recreate the '
            'run after switching engines (volumes are not portable).'
            if kind == 'podman' else None
        ),
    }


def check_platform_layout(platform_repo):
    """Refuse a Platform that predates the layout contract or names another application root."""
    path = Path(platform_repo) / 'ci/py313/layout.py'
    try:
        match = LAYOUT_DEFAULT_RE.search(path.read_text())
    except OSError:
        match = None
    if not match:
        fail('Platform has no ci/py313/layout.py: this replay installs at ' + APP_ROOT + ' and needs a Platform that does')
    if match.group(1) != APP_ROOT:
        fail('Platform layout default %s differs from the replay application root %s' % (match.group(1), APP_ROOT))


def read_json(path):
    return json.loads(Path(path).read_text())


def normalize_image_repository(repository):
    """Normalize Docker Hub's optional registry/library prefixes for digest comparison."""
    repository = repository.lower()
    if repository.startswith('library/'):
        return repository[len('library/'):]
    for prefix in ('docker.io/library/', 'index.docker.io/library/', 'registry-1.docker.io/library/'):
        if repository.startswith(prefix):
            return repository[len(prefix):]
    for prefix in ('docker.io/', 'index.docker.io/', 'registry-1.docker.io/'):
        if repository.startswith(prefix):
            return repository[len(prefix):]
    return repository


def image_reference_parts(reference):
    match = IMAGE_REFERENCE_RE.fullmatch(reference) if isinstance(reference, str) else None
    if not match:
        return None
    repository = match.group('repository')
    if ':' in repository.rsplit('/', 1)[-1]:
        return None
    return normalize_image_repository(repository), match.group('digest')


def validate_image_lock(image_lock):
    required = {'schema_version', 'verified_on', 'registry_manifest_type',
                'verification_command', 'services'}
    if not isinstance(image_lock, dict) or set(image_lock) != required:
        fail('Infrastructure image lock has an invalid schema')
    if type(image_lock['schema_version']) is not int or image_lock['schema_version'] != 1:
        fail('Unsupported infrastructure image lock schema version')
    try:
        datetime.date.fromisoformat(image_lock['verified_on'])
    except (TypeError, ValueError):
        fail('Infrastructure image lock has an invalid verification date')
    if image_lock['registry_manifest_type'] != IMAGE_INDEX_MEDIA_TYPE:
        fail('Infrastructure image lock is not an OCI image index lock')
    if image_lock['verification_command'] != 'docker buildx imagetools inspect <source_tag>':
        fail('Infrastructure image lock has an unexpected verification command')
    services = image_lock['services']
    if not isinstance(services, dict) or set(services) != set(SERVICES):
        fail('Infrastructure image lock does not cover every service')
    record_keys = {'source_tag', 'manifest_version', 'version_source', 'reference', 'platform_manifests'}
    for name, record in services.items():
        if not isinstance(record, dict) or set(record) != record_keys:
            fail('Infrastructure image lock has an invalid service record: ' + name)
        if not isinstance(record['source_tag'], str) or not IMAGE_TAG_RE.fullmatch(record['source_tag']):
            fail('Infrastructure image lock has an invalid source tag: ' + name)
        parts = image_reference_parts(record['reference'])
        if not parts:
            fail('Infrastructure image lock has an invalid digest reference: ' + name)
        source_repository = record['source_tag'].rsplit(':', 1)[0]
        if normalize_image_repository(source_repository) != parts[0]:
            fail('Infrastructure image lock source tag and digest repository differ: ' + name)
        if record['manifest_version'] is not None and (
                not isinstance(record['manifest_version'], str) or not record['manifest_version']):
            fail('Infrastructure image lock has an invalid manifest version: ' + name)
        if not isinstance(record['version_source'], str) or not record['version_source']:
            fail('Infrastructure image lock has no version evidence description: ' + name)
        manifests = record['platform_manifests']
        if not isinstance(manifests, dict):
            fail('Infrastructure image lock has invalid platform manifests: ' + name)
        if any(not isinstance(platform, str) for platform in manifests):
            fail('Infrastructure image lock has an invalid platform: ' + name)
        if 'linux/amd64' not in manifests or not any(
                platform == 'linux/arm64' or platform.startswith('linux/arm64/')
                for platform in manifests):
            fail('Infrastructure image lock lacks amd64/arm64 manifests: ' + name)
        for platform, digest in manifests.items():
            if not isinstance(platform, str) or not re.fullmatch(r'linux/[a-z0-9_]+(?:/[a-z0-9_.-]+)?', platform):
                fail('Infrastructure image lock has an invalid platform: ' + name)
            if not isinstance(digest, str) or not IMAGE_DIGEST_RE.fullmatch(digest):
                fail('Infrastructure image lock has an invalid platform digest: ' + name)
    return image_lock


def load_image_lock():
    try:
        image_lock = read_json(IMAGE_LOCK_PATH)
    except (OSError, json.JSONDecodeError) as exc:
        fail('Unable to read infrastructure image lock: ' + str(exc))
    return validate_image_lock(image_lock)


def validate_runtime_lock(runtime_lock):
    required = {'schema_version', 'repository', 'tag', 'stage', 'registry_manifest_type',
                'index_digest', 'platforms', 'devstack_commit', 'built_on'}
    if not isinstance(runtime_lock, dict) or set(runtime_lock) != required:
        fail('Runtime image lock has an invalid schema')
    if type(runtime_lock['schema_version']) is not int or runtime_lock['schema_version'] != 1:
        fail('Unsupported runtime image lock schema version')
    if runtime_lock['repository'] != RUNTIME_REPOSITORY:
        fail('Runtime image lock repository must be ' + RUNTIME_REPOSITORY)
    tag = runtime_lock['tag']
    if not isinstance(tag, str) or not IMAGE_TAG_RE.fullmatch('x:' + tag) or not re.search(r'\d{8}', tag):
        fail('Runtime image lock tag must be an explicit dated tag')
    if not isinstance(runtime_lock['stage'], str) or not runtime_lock['stage']:
        fail('Runtime image lock has no build stage')
    if runtime_lock['registry_manifest_type'] != IMAGE_INDEX_MEDIA_TYPE:
        fail('Runtime image lock is not an OCI image index lock')
    if not isinstance(runtime_lock['index_digest'], str) or not IMAGE_DIGEST_RE.fullmatch(runtime_lock['index_digest']):
        fail('Runtime image lock has an invalid index digest')
    if (not isinstance(runtime_lock['devstack_commit'], str)
            or not re.fullmatch(r'[0-9a-f]{40}', runtime_lock['devstack_commit'])):
        fail('Runtime image lock has an invalid source commit')
    try:
        datetime.date.fromisoformat(runtime_lock['built_on'])
    except (TypeError, ValueError):
        fail('Runtime image lock has an invalid build date')
    platforms = runtime_lock['platforms']
    if not isinstance(platforms, dict) or set(platforms) != {'linux/amd64', 'linux/arm64'}:
        fail('Runtime image lock must carry exactly linux/amd64 and linux/arm64 manifests')
    for digest in platforms.values():
        if not isinstance(digest, str) or not IMAGE_DIGEST_RE.fullmatch(digest):
            fail('Runtime image lock has an invalid platform digest')
    return runtime_lock


def load_runtime_lock():
    try:
        runtime_lock = read_json(RUNTIME_LOCK_PATH)
    except (OSError, json.JSONDecodeError) as exc:
        fail('Unable to read runtime image lock: ' + str(exc))
    return validate_runtime_lock(runtime_lock)


def runtime_lock_reference(runtime_lock):
    return runtime_lock['repository'] + '@' + runtime_lock['index_digest']


def runtime_is_local_id(reference):
    return isinstance(reference, str) and bool(IMAGE_DIGEST_RE.fullmatch(reference))


def locked_record(name):
    """Lock record for a selected image: a service entry or the runtime index lock."""
    if name != 'runtime':
        return load_image_lock()['services'][name]
    runtime_lock = load_runtime_lock()
    return {'source_tag': runtime_lock['repository'] + ':' + runtime_lock['tag'], 'manifest_version': None,
            'reference': runtime_lock_reference(runtime_lock), 'platform_manifests': runtime_lock['platforms']}


def locked_platform(platform, manifests, name):
    candidates = [platform]
    if platform == 'linux/arm64':
        candidates.append('linux/arm64/v8')
    elif platform == 'linux/arm64/v8':
        candidates.append('linux/arm64')
    matching = next((key for key in candidates if key in manifests), None)
    if matching is None:
        fail('Selected service image platform is not present in the reviewed index: ' + name)
    return manifests[matching]


def save_new(path, value):
    path = Path(path)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as stream:
        stream.write(json.dumps(value, indent=2, sort_keys=True) + '\n')


def related_paths(left, right):
    return left == right or left in right.parents or right in left.parents


def resolved_path(path):
    try:
        return Path(path).resolve(strict=False)
    except (OSError, RuntimeError) as exc:
        fail('Unable to resolve path: ' + str(path) + ': ' + str(exc))


def validate_path_isolation(config, source_repositories=None):
    paths = {key: resolved_path(config[key]) for key in (
        'evidence_dir', 'export_dir', 'secret_env', 'credentials_file', 'jwt_file'
    )}
    for index, (left_name, left) in enumerate(paths.items()):
        for right_name, right in list(paths.items())[index + 1:]:
            if related_paths(left, right):
                fail('Replay output and protected input paths must be disjoint after resolution: ' +
                     left_name + '=' + str(left) + ' ' + right_name + '=' + str(right))
    sources = source_repositories if source_repositories is not None else {
        key.removesuffix('_repo'): config[key] for key in ('platform_repo', 'devstack_repo', 'theme_repo', 'discovery_repo')
        if key in config
    }
    sources = {name: resolved_path(path) for name, path in sources.items()}
    for output_name in ('evidence_dir', 'export_dir', 'secret_env'):
        output = paths[output_name]
        for source_name, source in sources.items():
            if related_paths(output, source):
                fail(output_name + ' must be outside ' + source_name + '_repo after path resolution')


def source_repository_roots(config):
    roots = {}
    for key in ('platform', 'devstack'):
        configured = resolved_path(config[key + '_repo'])
        try:
            actual = Path(subprocess.check_output(
                ['git', '-C', str(config[key + '_repo']), 'rev-parse', '--show-toplevel'], text=True
            ).strip()).resolve(strict=True)
        except (OSError, subprocess.CalledProcessError) as exc:
            fail('Unable to identify ' + key + ' repository root: ' + str(exc))
        if configured != actual:
            fail(key + '_repo must name the Git checkout root: ' + str(actual))
        roots[key] = actual
    if related_paths(roots['platform'], roots['devstack']):
        fail('platform_repo and devstack_repo must be separate checkouts')
    return roots


def load_config(path):
    config = read_json(path)
    if set(config) - OPTIONAL != REQUIRED:
        fail('Configuration keys differ: missing=' + str(sorted(REQUIRED - set(config))) +
             ' extra=' + str(sorted(set(config) - REQUIRED - OPTIONAL)))
    if config.get('platform_mount', 'snapshot') not in PLATFORM_MOUNTS:
        fail('platform_mount must be one of ' + ', '.join(PLATFORM_MOUNTS))
    token = config['run_id']
    if not re.fullmatch(r'[a-z][a-z0-9_-]{2,48}', token):
        fail('Invalid run_id')
    for key in ('evidence_dir', 'export_dir', 'platform_repo', 'devstack_repo', 'secret_env', 'credentials_file', 'jwt_file',
                *(['theme_repo'] if 'theme_repo' in config else [])):
        value = Path(config[key])
        if not value.is_absolute() or '..' in value.parts:
            fail('Expected absolute normalized path: ' + key)
    if 'theme_repo' in config:
        theme = resolved_path(config['theme_repo'])
        for key in ('platform_repo', 'devstack_repo'):
            if related_paths(theme, resolved_path(config[key])):
                fail('theme_repo must be separate from ' + key)
    validate_path_isolation(config)
    for key in ('platform_commit', 'devstack_commit', 'theme_commit'):
        if not re.fullmatch(r'[0-9a-f]{40}', config[key]):
            fail('Expected full commit SHA: ' + key)
    for key in ('lms_port', 'cms_port'):
        if type(config[key]) is not int or not 1024 <= config[key] <= 65535:
            fail('Invalid port: ' + key)
    if config['lms_port'] == config['cms_port']:
        fail('Ports must differ')
    names = [config[k] for k in ('runtime_container', 'runtime_volume', 'network', 'database', 'test_database',
                                'mongo_database', 'cache_prefix', 'es_prefix', 'queue_prefix')]
    if set(config['services']) != set(SERVICES) or set(config['images']) != {*SERVICES, 'runtime'}:
        fail('Specify all service identities and all images explicitly')
    for service, record in config['services'].items():
        expected = {'container', 'volume'} if service in ('mysql', 'mongo', 'rabbitmq', 'elasticsearch') else {'container'}
        if set(record) != expected:
            fail('Unexpected service fields: ' + service)
        names.extend(record.values())
    for name in names:
        if not re.fullmatch(r'[a-z][a-z0-9_-]{2,100}', name) or token not in name:
            fail('Every resource/namespace must contain run_id and safe characters')
    if not config['database'].startswith('py313_rebuild_'):
        fail('Fresh local schema requires py313_rebuild_ database prefix')
    if len(set(names)) != len(names):
        # SQL/Mongo/cache prefixes can match across physically independent services.
        physical = physical_names(config)
        if len(set(physical)) != len(physical):
            fail('Physical resource names must be distinct')
    for name, image in config['images'].items():
        if not isinstance(image, str) or not image or any(x.isspace() for x in image):
            fail('Invalid image: ' + name)
    locked_services = load_image_lock()['services']
    for service in SERVICES:
        reference = config['images'][service]
        if not image_reference_parts(reference):
            fail('Service image must use repository@sha256 digest: ' + service)
        if reference != locked_services[service]['reference']:
            fail('Service image differs from reviewed digest lock: ' + service)
    runtime = config['images']['runtime']
    if not runtime_is_local_id(runtime) and runtime != runtime_lock_reference(load_runtime_lock()):
        fail('Runtime image must be a local sha256 image ID or the reference in runtime-image.lock.json')
    if not re.fullmatch(r'course-v1:[A-Za-z0-9_-]+\+[A-Za-z0-9_-]+\+[A-Za-z0-9_-]+', config['course_key']) or token not in config['course_key']:
        fail('Course key must be explicit and contain run_id')
    if discovery_enabled(config):
        validate_discovery(config)
    if xqueue_enabled(config):
        validate_xqueue(config)
    if certs_enabled(config):
        validate_certs(config)
    if veda_enabled(config):
        validate_veda(config)
    return config


def validate_discovery(config):
    """Validate and default the optional discovery sidecar; absent keys leave an existing run untouched."""
    repo = Path(config['discovery_repo'])
    if not repo.is_absolute() or '..' in repo.parts:
        fail('Expected absolute normalized path: discovery_repo')
    if 'discovery_image' not in config:
        fail('discovery_repo requires discovery_image')
    image = config['discovery_image']
    if not isinstance(image, str) or not image or any(x.isspace() for x in image):
        fail('Invalid image: discovery_image')
    if not (image_reference_parts(image) or image.startswith('sha256:') or IMAGE_TAG_RE.fullmatch(image)):
        fail('discovery_image must be repository@sha256 digest, a local sha256 image ID, or a repository:tag')
    port = config.setdefault('discovery_port', DISCOVERY_DEFAULT_PORT)
    if type(port) is not int or not 1024 <= port <= 65535:
        fail('Invalid port: discovery_port')
    if port in (config['lms_port'], config['cms_port']):
        fail('discovery_port must differ from lms_port and cms_port')
    database = config.setdefault('discovery_database', 'discovery_' + config['run_id'])
    if not re.fullmatch(r'[a-z][a-z0-9_]{2,100}', database):
        fail('Invalid database name: discovery_database')
    if database in (config['database'], config['test_database']):
        fail('discovery_database must differ from database and test_database')
    for name in discovery_names(config).values():
        if not re.fullmatch(r'[a-z][a-z0-9_-]{2,100}', name):
            fail('Discovery resource name must use safe characters: ' + name)


def discovery_enabled(config):
    return 'discovery_repo' in config


def xqueue_enabled(config):
    return 'xqueue_repo' in config


def validate_xqueue(config):
    """Validate and default the optional XQueue sidecar; absent keys leave an existing run untouched."""
    repo = Path(config['xqueue_repo'])
    if not repo.is_absolute() or '..' in repo.parts:
        fail('Expected absolute normalized path: xqueue_repo')
    if 'xqueue_commit' in config and not re.fullmatch(r'[0-9a-f]{40}', str(config['xqueue_commit'])):
        fail('Invalid xqueue_commit: expected a full 40-character commit id')
    if 'xqueue_image' not in config:
        fail('xqueue_repo requires xqueue_image')
    image = config['xqueue_image']
    if not isinstance(image, str) or not image or any(x.isspace() for x in image):
        fail('Invalid image: xqueue_image')
    if not (image_reference_parts(image) or image.startswith('sha256:') or IMAGE_TAG_RE.fullmatch(image)):
        fail('xqueue_image must be repository@sha256 digest, a local sha256 image ID, or a repository:tag')
    port = config.setdefault('xqueue_port', XQUEUE_DEFAULT_PORT)
    if type(port) is not int or not 1024 <= port <= 65535:
        fail('Invalid port: xqueue_port')
    reserved = [config['lms_port'], config['cms_port']]
    if 'discovery_port' in config:
        reserved.append(config['discovery_port'])
    if port in reserved:
        fail('xqueue_port must differ from lms_port, cms_port and discovery_port')
    database = config.setdefault('xqueue_database', 'xqueue_' + config['run_id'])
    if not re.fullmatch(r'[a-z][a-z0-9_]{2,100}', database):
        fail('Invalid database name: xqueue_database')
    if database in (config['database'], config['test_database']):
        fail('xqueue_database must differ from database and test_database')
    if 'discovery_database' in config and database == config['discovery_database']:
        fail('xqueue_database must differ from discovery_database')
    for name in xqueue_names(config).values():
        if not re.fullmatch(r'[a-z][a-z0-9_-]{2,100}', name):
            fail('XQueue resource name must use safe characters: ' + name)


def xqueue_names(config):
    """Derived container/volume names; both carry run_id so they stay inside this run's namespace."""
    return {'container': config['run_id'] + XQUEUE_CONTAINER_SUFFIX,
            'volume': config['run_id'] + XQUEUE_VOLUME_SUFFIX,
            'database': config['xqueue_database']}


def xqueue_url(config):
    return 'http://localhost:%d' % config['xqueue_port']


def xqueue_test_database(config):
    """The granted MySQL database XQueue's Django test runner uses."""
    return config['xqueue_database'] + XQUEUE_TEST_DATABASE_SUFFIX


def xqueue_secret_key(config):
    """Django SECRET_KEY for this run's XQueue sidecar, derived from the run startup secret.

    Same pattern as discovery_oidc_credentials: per-run, never committed, stable for the life of the
    run. LMS and the certificates agent do not use this value; they authenticate with USERS /
    QUEUE_PASS.
    """
    secret = secret_values(config).get('BRINGUP_STARTUP_SECRET_KEY', '')
    if not secret:
        fail('The run has no BRINGUP_STARTUP_SECRET_KEY to derive XQUEUE_SECRET_KEY from')
    salt = 'py313.replay.xqueue-secret-key:'
    return hashlib.sha256((salt + secret).encode('utf-8')).hexdigest()


def xqueue_django_users(config):
    """The account the queue is protected with, shared by all three participants.

    XQueue authenticates callers against its own `auth_user` rows, so one account has to be agreed by
    three processes in three containers: the LMS (posts submissions), the agent (pulls them) and
    XQueue itself (verifies them). The run already provisions `BRINGUP_STARTUP_XQUEUE_PASSWORD` for
    exactly this, so reusing it means the three cannot drift and no credential is derived twice.
    """
    password = secret_values(config).get('BRINGUP_STARTUP_XQUEUE_PASSWORD', '')
    if not password:
        fail('The run has no BRINGUP_STARTUP_XQUEUE_PASSWORD to protect the queue with')
    return {'lms': password}


def xqueue_environment(config):
    """Environment for the XQueue container. Reuses this run's MySQL and its credentials."""
    secrets = secret_values(config)
    names = xqueue_names(config)
    users = xqueue_django_users(config)
    return {
        'DJANGO_SETTINGS_MODULE': XQUEUE_SETTINGS,
        'DB_HOST': config['services']['mysql']['container'],
        'DB_PORT': '3306',
        'DB_NAME': names['database'],
        'DB_USER': 'edxapp',
        'DB_PASSWORD': secrets.get('BRINGUP_MYSQL_PASSWORD', ''),
        # XQueue's own login, used by the LMS when it posts a submission. One entry, matching the
        # production role default; `manage.py update_users` reads this JSON blob.
        'USERS': '{"lms":"%s"}' % users['lms'],
        'XQUEUES': json.dumps(XQUEUE_QUEUES),
        'XQUEUE_SECRET_KEY': xqueue_secret_key(config),
        # `test_settings` would otherwise rotate its log into the bind-mounted checkout.
        'XQUEUE_LOG_DIR': XQUEUE_LOG_DIR,
    }


def certs_enabled(config):
    return 'certs_repo' in config


def validate_certs(config):
    """Validate and default the optional certificates-agent sidecar."""
    repo = Path(config['certs_repo'])
    if not repo.is_absolute() or '..' in repo.parts:
        fail('Expected absolute normalized path: certs_repo')
    if 'certs_commit' in config and not re.fullmatch(r'[0-9a-f]{40}', str(config['certs_commit'])):
        fail('Invalid certs_commit: expected a full 40-character commit id')
    if 'certs_image' not in config:
        fail('certs_repo requires certs_image')
    image = config['certs_image']
    if not isinstance(image, str) or not image or any(x.isspace() for x in image):
        fail('Invalid image: certs_image')
    if not (image_reference_parts(image) or image.startswith('sha256:') or IMAGE_TAG_RE.fullmatch(image)):
        fail('certs_image must be repository@sha256 digest, a local sha256 image ID, or a repository:tag')
    port = config.setdefault('certs_port', CERTS_DEFAULT_PORT)
    if type(port) is not int or not 1024 <= port <= 65535:
        fail('Invalid port: certs_port')
    reserved = [config['lms_port'], config['cms_port']]
    for key in ('discovery_port', 'xqueue_port'):
        if key in config:
            reserved.append(config[key])
    if port in reserved:
        fail('certs_port must differ from lms_port, cms_port, discovery_port and xqueue_port')
    # The agent pulls from XQueue, so it cannot be enabled without it.
    if not xqueue_enabled(config):
        fail('certs_repo requires xqueue_repo: the agent has no queue to pull from otherwise')
    if 'certs_key_id' in config and not re.fullmatch(r'[0-9A-Fa-f]{8,40}', config['certs_key_id']):
        fail('Invalid certs_key_id: expected a GnuPG key id or fingerprint')
    for name in certs_names(config).values():
        if not re.fullmatch(r'[a-z][a-z0-9_-]{2,100}', name):
            fail('Certificates resource name must use safe characters: ' + name)


def certs_names(config):
    """Derived container/volume names; both carry run_id so they stay inside this run's namespace."""
    return {'container': config['run_id'] + CERTS_CONTAINER_SUFFIX,
            'volume': config['run_id'] + CERTS_VOLUME_SUFFIX}


def veda_enabled(config):
    return 'veda_repo' in config


def validate_veda(config):
    """Validate and default the optional VEDA video-pipeline sidecar."""
    repo = Path(config['veda_repo'])
    if not repo.is_absolute() or '..' in repo.parts:
        fail('Expected absolute normalized path: veda_repo')
    if 'veda_commit' in config and not re.fullmatch(r'[0-9a-f]{40}', str(config['veda_commit'])):
        fail('Invalid veda_commit: expected a full 40-character commit id')
    if not (repo / 'docker' / 'py313' / 'docker-compose.yml').is_file():
        fail('veda_repo has no docker/py313/docker-compose.yml: %s' % repo)
    if 'veda_worker_repo' in config:
        worker = Path(config['veda_worker_repo'])
        if not worker.is_absolute() or '..' in worker.parts or not worker.is_dir():
            fail('Expected absolute directory path: veda_worker_repo')
    port = config.setdefault('veda_port', VEDA_DEFAULT_PORT)
    if type(port) is not int or not 1024 <= port <= 65535 or port + 3 > 65535:
        fail('Invalid port: veda_port (veda_port..veda_port+3 must be valid host ports)')
    reserved = [config['lms_port'], config['cms_port']]
    for key in ('discovery_port', 'xqueue_port', 'certs_port'):
        if key in config:
            reserved.append(config[key])
    if any(port + offset in reserved for offset in range(4)):
        fail('veda_port..veda_port+3 must differ from lms_port, cms_port and the other sidecar ports')
    for name in veda_names(config).values():
        if not re.fullmatch(r'[a-z][a-z0-9_-]{2,100}', name):
            fail('VEDA resource name must use safe characters: ' + name)


def veda_names(config):
    """Derived container names; each carries run_id so they stay inside this run's namespace."""
    return {service: '%s-veda-%s' % (config['run_id'], service) for service in VEDA_SERVICES}


def certs_url(config):
    """Host-side address of the published certificate directory."""
    return 'http://localhost:%d' % config['certs_port']


def certs_environment(config):
    """The agent's env.json: queue location, bucket and the URLs it writes into certificates.

    S3 is the agent's only destination; a run points it at the shared LocalStack through
    `certs_auth`. The URLs are the host-side, path-style address of the bucket, because that is what
    a learner's browser can reach: `localstack:4566` only resolves inside the devstack network. The
    agent uses a configured URL as is when an endpoint is set, instead of deriving an AWS one.
    """
    base = LOCALSTACK_HOST_ENDPOINT + '/' + CERTS_BUCKET
    return {
        'QUEUE_NAME': CERTS_QUEUE_NAME,
        'QUEUE_URL': 'http://' + XQUEUE_ALIAS + ':' + str(XQUEUE_RUNSERVER_PORT),
        'QUEUE_POLL_FREQUENCY': 2,
        'CERT_BUCKET': CERTS_BUCKET,
        'CERT_DOWNLOAD_URL': base,
        'CERT_VERIFY_URL': base,
        'CERT_URL': base,
        'CERT_GPG_DIR': CERTS_GPG_DIR,
        'CERT_KEY_ID': config.get('certs_key_id', ''),
        'LOG_DIR': CERTS_LOG_DIR,
        'LOGGING_ENV': 'devstack',
        'LOGGING_DEV_ENV': True,
        'LOCAL_LOGLEVEL': 'DEBUG',
    }


def certs_auth(config):
    """The agent's auth.json: the queue account it logs in with, and where its S3 is.

    The same `lms` account the platform posts with, derived once per run, so the two halves cannot
    drift and no credential has to be written into a committed config file. `CERT_AWS_ENDPOINT` and
    the credential pair are read from this file, not env.json, and setting the endpoint here is the
    only thing that sends uploads to LocalStack: a deployment that never sets it uses real AWS.
    """
    return {
        'QUEUE_USER': 'lms',
        'QUEUE_PASS': xqueue_django_users(config)['lms'],
        'CERT_AWS_ENDPOINT': LOCALSTACK_ENDPOINT,
        'CERT_AWS_REGION': LOCALSTACK_REGION,
        'CERT_AWS_ID': LOCALSTACK_CREDENTIAL,
        'CERT_AWS_KEY': LOCALSTACK_CREDENTIAL,
        # auth.json, not env.json: `settings.py` reads CERT_TEMPLATE_DIR inside the auth.json block,
        # so putting it in env.json silently leaves the compiled-in platform path in force.
        'CERT_TEMPLATE_DIR': CERTS_TEMPLATE_DIR,
    }


def discovery_names(config):
    """Derived container/volume names; both carry run_id so they stay inside this run's namespace."""
    return {'container': config['run_id'] + DISCOVERY_CONTAINER_SUFFIX,
            'volume': config['run_id'] + DISCOVERY_VOLUME_SUFFIX,
            'database': config['discovery_database']}


def discovery_url(config):
    return 'http://localhost:%d' % config['discovery_port']


def discovery_test_database(config):
    """The granted MySQL database discovery's Django test runner uses."""
    return config['discovery_database'] + DISCOVERY_TEST_DATABASE_SUFFIX


def discovery_oidc_credentials(config):
    """Derive the DOT client credentials discovery uses to call this run's LMS.

    Discovery reads course metadata with the OAuth2 client-credentials grant, so the LMS needs a
    DOT Application whose client_id/secret discovery knows. Both are derived from this run's
    startup secret instead of stored in the config: that keeps them per-run unique and out of
    committed files, and avoids adding a provision-secrets key, which would change the config
    hash -- and therefore invalidate -- every run created before discovery existed.
    """
    secret = secret_values(config).get('BRINGUP_STARTUP_SECRET_KEY', '')
    if not secret:
        fail('The run has no BRINGUP_STARTUP_SECRET_KEY to derive the discovery OAuth2 credentials from')
    salt = 'py313.replay.discovery-oidc:'
    return {
        'DISCOVERY_OIDC_KEY': hashlib.sha256((salt + secret + ':client-id').encode('utf-8')).hexdigest()[:40],
        'DISCOVERY_OIDC_SECRET': hashlib.sha256((salt + secret + ':client-secret').encode('utf-8')).hexdigest(),
    }


def discovery_lms_domain(config):
    """In-network host:port of this run's LMS, the value discovery's django_site.domain needs."""
    return config['runtime_container'] + ':' + str(APP_LMS_PORT)


# The LMS signs JWTs with these two strings; discovery rejects a token whose `iss` or `aud`
# does not match. Both sides are derived here, from one expression, because a mismatch only
# shows up as a 401 on a metadata call, far from the setting that caused it.
def lms_jwt_issuer(config):
    return 'http://localhost:%d/oauth2' % config['lms_port']


def lms_jwt_audience(config):
    return config['run_id'] + '-lms'


def discovery_environment(config):
    """Environment for the discovery container. Reuses this run's MySQL/memcached and their credentials."""
    secrets = secret_values(config)
    names = discovery_names(config)
    return {
        'DJANGO_SETTINGS_MODULE': DISCOVERY_SETTINGS,
        # `settings.py313` enables DEBUG, accepts any Host header and may fall back to a
        # repository-published JWT secret, so it refuses to import unless this says the run is
        # local. Written to the container env file rather than passed ad hoc, so every phase
        # (check, migrate, seed, test, services) gets it from one place.
        'DISCOVERY_LOCAL_RUN': '1',
        'DB_HOST': config['services']['mysql']['container'],
        'DB_PORT': '3306',
        'DB_NAME': names['database'],
        'DB_USER': 'edxapp',
        'DB_PASSWORD': secrets.get('BRINGUP_MYSQL_PASSWORD', ''),
        'CACHE_LOCATION': config['services']['memcached']['container'] + ':11211',
        'DISCOVERY_CACHE_PREFIX': config['cache_prefix'],
        # Interop with this run's LMS: the platform signs JWTs with the shared startup secret, so reuse it
        # instead of a second self-signed key pair.
        'DISCOVERY_LMS_JWT_SECRET': secrets.get('BRINGUP_STARTUP_SECRET_KEY') or secrets.get('BRINGUP_SECRET_KEY', ''),
        'DISCOVERY_LMS_JWT_ISSUER': lms_jwt_issuer(config),
        'DISCOVERY_LMS_JWT_AUDIENCE': lms_jwt_audience(config),
        # Discovery reaches the LMS over the run network, not through the host loopback mapping.
        'DISCOVERY_LMS_URL': 'http://' + discovery_lms_domain(config),
        'DISCOVERY_STUDIO_URL': 'http://' + config['runtime_container'] + ':' + str(APP_CMS_PORT),
        **discovery_oidc_credentials(config),
    }


def physical_names(config):
    return [config['runtime_container'], config['runtime_volume'], config['network'],
            *[value for record in config['services'].values() for value in record.values()]]


def validate_network_subnet(value, existing_subnets=()):
    """Require a dedicated RFC1918 /24 that does not overlap Docker networks."""
    try:
        candidate = ipaddress.ip_network(value, strict=True)
    except (TypeError, ValueError) as exc:
        fail('network_subnet must be a canonical IPv4 /24: ' + str(exc))
    rfc1918 = (
        ipaddress.ip_network('10.0.0.0/8'),
        ipaddress.ip_network('172.16.0.0/12'),
        ipaddress.ip_network('192.168.0.0/16'),
    )
    if (not isinstance(candidate, ipaddress.IPv4Network) or candidate.prefixlen != 24
            or not any(candidate.subnet_of(network) for network in rfc1918)):
        fail('network_subnet must be a private IPv4 /24')
    for existing in existing_subnets:
        try:
            network = ipaddress.ip_network(existing, strict=False)
        except ValueError:
            continue
        if candidate.version == network.version and candidate.overlaps(network):
            fail('network_subnet overlaps an existing Docker network: ' + str(network))
    return str(candidate)


def docker_network_subnets():
    """Read configured Docker IPAM ranges without changing networks."""
    identities = subprocess.check_output(['docker', 'network', 'ls', '-q'], text=True).splitlines()
    subnets = []
    for identity in identities:
        inspected = json.loads(subprocess.check_output(['docker', 'network', 'inspect', identity], text=True))
        for network in inspected:
            for record in (network.get('IPAM') or {}).get('Config') or []:
                if record.get('Subnet'):
                    subnets.append(record['Subnet'])
    return subnets


def config_hash(config):
    return hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()


def validate_selected_image(config, name, container, image):
    """Verify that a selected container uses its locked image and record its platform."""
    if name not in {*SERVICES, 'runtime'}:
        fail('Unknown selected image: ' + str(name))
    expected = config['images'][name]
    expected_container = (config['runtime_container'] if name == 'runtime'
                          else config['services'][name]['container'])
    actual_container = container.get('name')
    if not isinstance(actual_container, str) or actual_container.lstrip('/') != expected_container:
        fail('Selected container name differs from configuration: ' + name)
    local_runtime = name == 'runtime' and runtime_is_local_id(expected)
    if local_runtime:
        configured_matches = container.get('configured_image') == expected
    else:
        configured_matches = image_reference_parts(container.get('configured_image')) == image_reference_parts(expected)
    if not configured_matches:
        fail('Selected container image reference differs from configuration: ' + name)
    labels = container.get('labels') or {}
    if labels.get('py313.replay.config') != config_hash(config):
        fail('Selected container ownership differs from configuration: ' + name)
    image_id = image.get('Id')
    if not isinstance(image_id, str) or not re.fullmatch(r'sha256:[0-9a-f]{64}', image_id):
        fail('Selected image has no valid image ID: ' + name)
    if container.get('image_id') != image_id:
        fail('Selected container image ID differs from inspected image: ' + name)
    repo_digests = image.get('RepoDigests') or []
    if not isinstance(repo_digests, list) or any(not isinstance(value, str) for value in repo_digests):
        fail('Selected image has invalid repository digest metadata: ' + name)
    lock_record = None
    locked_manifest_digest = None
    if local_runtime:
        if expected != image_id:
            fail('Selected runtime image ID differs from configured identity')
    else:
        lock_record = locked_record(name)
        expected_parts = image_reference_parts(expected)
        actual_parts = [image_reference_parts(value) for value in repo_digests]
        if not any(parts == expected_parts for parts in actual_parts):
            fail('Selected service image does not carry its locked repository digest: ' + name)
    os_name = image.get('Os')
    architecture = image.get('Architecture')
    if os_name != 'linux' or not architecture:
        fail('Selected image has no supported platform identity: ' + name)
    variant = image.get('Variant')
    platform = os_name + '/' + architecture + ('/' + variant if variant else '')
    if lock_record:
        locked_manifest_digest = locked_platform(platform, lock_record['platform_manifests'], name)
    return {
        'container': expected_container,
        'configured_image': expected,
        'container_configured_image': container.get('configured_image'),
        'image_id': image_id,
        'repo_digests': sorted(repo_digests),
        'source_tag': lock_record['source_tag'] if lock_record else None,
        'manifest_version': lock_record['manifest_version'] if lock_record else None,
        'index_digest': image_reference_parts(expected)[1] if lock_record else None,
        'locked_platform_manifest_digest': locked_manifest_digest,
        'platform': {'os': os_name, 'architecture': architecture, 'variant': variant},
    }


def check_conflicts(config, inventory):
    expected = set(physical_names(config))
    existing = set(inventory['containers']) | set(inventory['volumes']) | set(inventory['networks'])
    conflicts = sorted(expected & existing)
    if conflicts:
        fail('Refusing existing resources: ' + ', '.join(conflicts))


def inventory():
    return {label: subprocess.check_output(['docker', *command, '--format', '{{.Name}}' if label != 'containers' else '{{.Names}}'],
                                         text=True).splitlines()
            for label, command in [('containers', ['ps', '-a']), ('volumes', ['volume', 'ls']), ('networks', ['network', 'ls'])]}


def require_protected(path):
    path = Path(path)
    if not path.is_file() or path.is_symlink() or stat.S_IMODE(path.stat().st_mode) & 0o077:
        fail('Expected private regular file with mode 600 or stricter: ' + str(path))
    return path


def secret_values(config):
    path = require_protected(config['secret_env'])
    values = dict(line.split('=', 1) for line in path.read_text().splitlines() if line and not line.startswith('#'))
    if set(values) != SECRET_KEYS or any(not re.fullmatch(r'[0-9a-f]{48}', value) for value in values.values()):
        fail('Protected env must contain only six generated service secrets; namespaces belong in config')
    return values


def redact_values(config):
    values = list(secret_values(config).values())
    fixture = read_json(require_protected(config['credentials_file']))
    values += [row['password'] for row in fixture.values()
               if isinstance(row, dict) and isinstance(row.get('password'), str)]
    values += [line for line in require_protected(config['jwt_file']).read_text().splitlines() if not line.startswith('---')]
    return sorted(set(filter(None, values)), key=len, reverse=True)


def environment(config):
    # Do not inherit any BRINGUP_* from a previously selected run.
    env = {key: value for key, value in os.environ.items()
           if (not key.startswith('BRINGUP_') and not key.startswith('DISCOVERY_')) or key in DEV_SUPERUSER_KEYS}
    env.update(secret_values(config))
    env.update(BRINGUP_MYSQL_USER='edxapp', BRINGUP_MONGO_USER='edxapp', BRINGUP_RABBITMQ_USER='edxapp',
               BRINGUP_RUNTIME_CONTAINER=config['runtime_container'], BRINGUP_SECRET_ENV_FILE=config['secret_env'],
               BRINGUP_APP_ROOT=APP_ROOT, BRINGUP_PLATFORM_ROOT=APP_SOURCE, PYTHONPATH='/startup/settings',
               BRINGUP_REPLAY_ID=config['run_id'],
               BRINGUP_DATABASE_NAME=config['database'], BRINGUP_TEST_DATABASE_NAME=config['test_database'], BRINGUP_MONGO_DB=config['mongo_database'],
               BRINGUP_CACHE_PREFIX=config['cache_prefix'], BRINGUP_ES_INDEX_PREFIX=config['es_prefix'],
               BRINGUP_TASK_QUEUE_PREFIX=config['queue_prefix'], BRINGUP_ACCEPTANCE_COURSE_ID=config['course_key'],
               BRINGUP_XMODULE_BUILD_ROOT=APP_STATE + '/xmodule-source-build-v1',
               BRINGUP_LMS_DOMAIN='localhost:' + str(config['lms_port']), BRINGUP_CMS_DOMAIN='localhost:' + str(config['cms_port']),
               BRINGUP_LMS_ROOT_URL='http://localhost:' + str(config['lms_port']),
               BRINGUP_CMS_ROOT_URL='http://localhost:' + str(config['cms_port']))
    if 'xqueue_repo' in config:
        # One address for XQueue, used by both the platform (it posts submissions) and the agent (it
        # pulls them). The network alias is the same one an upstream devstack uses.
        env['BRINGUP_XQUEUE_URL'] = 'http://' + XQUEUE_ALIAS + ':' + str(XQUEUE_RUNSERVER_PORT)
        env['BRINGUP_XQUEUE_USER'] = 'lms'
    if 'certs_repo' in config:
        # The agent posts the result back to the URL the LMS builds from SITE_NAME, and it lives in
        # another container: loopback would point at itself. The runtime container's own name resolves
        # on this network, so the callback works; a browser needs one /etc/hosts line to use the same
        # name, which is why the host-visible URLs stay on localhost everywhere else.
        # The scheme is always https (DEBUG is off), so the port has to be the terminator's.
        env['BRINGUP_LMS_SITE_NAME'] = config['runtime_container'] + ':' + str(LMS_TLS_PORT)
    if 'discovery_repo' in config:
        # The LMS-side seed registers the DOT Application that discovery authenticates with; both sides
        # must agree on the derived client credentials.
        env.update(discovery_oidc_credentials(config))
        env['DISCOVERY_LMS_DOMAIN'] = discovery_lms_domain(config)
        # Same two strings discovery validates against, so a token this LMS signs is accepted.
        env['BRINGUP_JWT_ISSUER'] = lms_jwt_issuer(config)
        env['BRINGUP_JWT_AUDIENCE'] = lms_jwt_audience(config)
    return env


def docker_image_inspect(reference):
    result = subprocess.run(['docker', 'image', 'inspect', '--format', '{{json .}}', reference],
                            capture_output=True, text=True)
    return json.loads(result.stdout) if result.returncode == 0 else None


def ensure_runtime_image(config, *, sleep=time.sleep):
    """Make the locked runtime reference present locally; None for a local image ID.

    A VPN can reset registry connections, so the pull is retried with backoff.
    """
    reference = config['images']['runtime']
    if runtime_is_local_id(reference):
        return None
    image = docker_image_inspect(reference)
    for delay in (*RUNTIME_PULL_BACKOFF, None):
        if image is not None:
            break
        pulled = subprocess.run(['docker', 'pull', '--quiet', reference], capture_output=True, text=True)
        image = docker_image_inspect(reference) if pulled.returncode == 0 else None
        if image is None and delay is not None:
            sleep(delay)
    if image is None:
        fail('Locked runtime image is not present and could not be pulled: ' + reference)
    parts = image_reference_parts(reference)
    if not any(image_reference_parts(value) == parts for value in image.get('RepoDigests') or []):
        fail('Local runtime image does not carry the locked repository digest')
    platform = image.get('Os', '') + '/' + image.get('Architecture', '') + (
        '/' + image['Variant'] if image.get('Variant') else '')
    locked_platform(platform, locked_record('runtime')['platform_manifests'], 'runtime')
    return {'reference': reference, 'image_id': image.get('Id'), 'repo_digests': sorted(image['RepoDigests']),
            'platform': platform}


def ensure_discovery_image(config, *, sleep=time.sleep):
    """Make the discovery image present locally; None when the run has no discovery sidecar.

    Discovery has no published py3.13 release, so a tag can only come from a local build and is
    never pulled. A digest is a published reference, fetched like the platform runtime image.
    Failing here keeps the message actionable: `create` would otherwise surface a bare
    `manifest unknown` from `docker run`, five stages later.
    """
    if not discovery_enabled(config):
        return None
    reference = config['discovery_image']
    image = docker_image_inspect(reference)
    if image is None and image_reference_parts(reference):
        for delay in (*RUNTIME_PULL_BACKOFF, None):
            pulled = subprocess.run(['docker', 'pull', '--quiet', reference], capture_output=True, text=True)
            image = docker_image_inspect(reference) if pulled.returncode == 0 else None
            if image is not None or delay is None:
                break
            sleep(delay)
    if image is None:
        fail('discovery_image is not present locally: %s\n'
             '  build it with: make py313-build-discovery DISCOVERY_REPO=%s'
             % (reference, config['discovery_repo']))
    return {'reference': reference, 'image_id': image.get('Id'),
            'platform': image.get('Os', '') + '/' + image.get('Architecture', '')}


def fresh_preflight(config, *, before_prepare):
    repositories = source_repository_roots(config)
    validate_path_isolation(config, repositories)
    engine = probe_container_engine()
    check_conflicts(config, inventory())
    network_subnet = validate_network_subnet(config['network_subnet'], docker_network_subnets())
    if before_prepare:
        if os.path.lexists(config['export_dir']):
            fail('Refusing existing export directory')
        if os.path.lexists(config['evidence_dir']):
            fail('Refusing existing evidence directory')
    for port in (config['lms_port'], config['cms_port']):
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', port))
    secret_values(config)
    for key in ('credentials_file', 'jwt_file'):
        require_protected(config[key])
    for key in ('platform', 'devstack'):
        repo = config[key + '_repo']
        actual = subprocess.check_output(['git', '-C', repo, 'rev-parse', 'HEAD'], text=True).strip()
        if actual != config[key + '_commit']:
            fail(key + ' HEAD changed')
        subprocess.run(['git', '-C', repo, 'diff', '--quiet', 'HEAD'], check=True)
    check_platform_layout(config['platform_repo'])
    report = {'configuration_sha256': config_hash(config), 'run_id': config['run_id'],
              'ports_available': True, 'resources_absent': True, 'network_subnet': network_subnet,
              'commits': commits(config), 'container_engine': engine}
    runtime_image = ensure_runtime_image(config)
    if runtime_image:
        report['runtime_image'] = runtime_image
    discovery_image = ensure_discovery_image(config)
    if discovery_image:
        report['discovery_image'] = discovery_image
    return report


def commits(config):
    return {key: config[key + '_commit'] for key in ('platform', 'devstack', 'theme')}


def live_commits(config):
    """Return the actual HEAD of each configured worktree, not the bring-up snapshot in config."""
    heads = {}
    for key in ('platform', 'devstack', 'theme'):
        repo = config.get(key + '_repo')
        if not repo:
            continue
        try:
            head = subprocess.check_output(['git', '-C', str(repo), 'rev-parse', 'HEAD'],
                                           text=True, stderr=subprocess.DEVNULL).strip()
        except (OSError, subprocess.CalledProcessError):
            head = None
        heads[key] = head
    return heads


def ownership(config):
    saved = read_json(Path(config['evidence_dir']) / 'config.json')
    if saved != config:
        fail('Evidence configuration differs from requested configuration')
    actual = json.loads(subprocess.check_output(['docker', 'inspect', '--format', '{{json .Config.Labels}}', config['runtime_container']], text=True))
    if actual.get('py313.replay.config') != config_hash(config):
        fail('Runtime does not belong to this exact replay configuration')


def ensure_runtime_log_dirs(config):
    """Create the LMS/CMS file-log directories the schema phase used to create once.

    XBlock and Django FileHandlers write under /edx/var/log/{lms,cms}. Schema creates them
    under capture(), so a later start/restart of a wiped volume (or a run that never reached
    schema) would leave FileNotFoundError on first request. Operator start/restart recreate
    them without evidence.
    """
    subprocess.run(
        ['docker', 'exec', config['runtime_container'], 'mkdir', '-p', '/edx/var/log/lms', '/edx/var/log/cms'],
        check=True, stdout=subprocess.DEVNULL)


def docker_exec(config, *args, settings=None, detached=False, interactive=False, extra_env=None):
    if interactive and detached:
        fail('Interactive and detached execution are mutually exclusive')
    ownership(config)
    env = environment(config)
    flags = [flag for key in sorted(env)
             if key.startswith('BRINGUP_') or key.startswith('DISCOVERY_') or key == 'PYTHONPATH'
             for flag in ('-e', key)]
    if extra_env:
        # Tool-level tolerance (uv, npm) that has no BRINGUP_ prefix and belongs to the caller.
        flags += [flag for key in sorted(extra_env) for flag in ('-e', key + '=' + extra_env[key])]
    if interactive:
        # Name only: the value comes from the caller's terminal at exec time.
        flags += ['-e', 'TERM']
    if settings:
        flags += ['-e', 'DJANGO_SETTINGS_MODULE=' + settings]
    return ['docker', 'exec', *(['-d'] if detached else []), *(['-it'] if interactive else []),
            '-w', APP_SOURCE,
            *flags, config['runtime_container'], *args]


def capture(config, label, command, *, show_output=True, extra_env=None):
    if not re.fullmatch(r'[a-zA-Z0-9_-]+', label):
        fail('Invalid output label')
    root = Path(config['evidence_dir'])
    replacements = redact_values(config)
    # Reserve before executing: duplicate outputs must never rerun a mutation.
    path = root / (label + '.txt')
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    start = datetime.datetime.now(datetime.timezone.utc).isoformat()
    try:
        env = environment(config)
        if extra_env:
            env.update(extra_env)
        result = subprocess.run(command, env=env, capture_output=True, text=True)
        output = result.stdout + result.stderr
        for value in replacements:
            output = output.replace(value, '<redacted>')
        with os.fdopen(fd, 'w') as stream:
            stream.write(output)
        fd = None
        command_text = json.dumps(command)
        for value in replacements:
            command_text = command_text.replace(value, '<redacted>')
        record = {'start': start, 'end': datetime.datetime.now(datetime.timezone.utc).isoformat(),
                  'run_id': config['run_id'], 'configuration_sha256': config_hash(config),
                  'commits': commits(config), 'live_commits': live_commits(config),
                  'command': json.loads(command_text), 'output': path.name, 'exit_code': result.returncode}
        with (root / 'commands.jsonl').open('a') as stream:
            stream.write(json.dumps(record, sort_keys=True) + '\n')
        (root / 'commands.jsonl').chmod(0o600)
        print(label, 'exit_code=' + str(result.returncode), output[-1400:] if show_output else '[output captured privately]', flush=True)
        if result.returncode:
            raise SystemExit(result.returncode)
    finally:
        if fd is not None:
            os.close(fd)


def manage(config, system, label, command, settings=None):
    if system not in ('lms', 'cms'):
        fail('Choose lms or cms')
    settings = settings or 'startup_' + system
    if settings not in ('startup_lms', 'startup_cms', 'startup_schema', 'exchange_acceptance'):
        fail('Only registered local settings are permitted')
    capture(config, label, docker_exec(config, APP_PYTHON, 'manage.py', system,
                                     *command, settings=settings))


def shell(config, system, label, script, settings=None):
    code = f'from pathlib import Path;exec(compile(Path({script!r}).read_text(),{script!r},"exec"))'
    manage(config, system, label, ['shell', '-c', code], settings=settings)
