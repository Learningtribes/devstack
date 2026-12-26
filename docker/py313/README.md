# Py3.13 local environment

## Quickstart: local LMS and Studio

Prerequisites: Docker with Compose v2 (about 16 GiB and 10 CPUs for the VM), `uv`, `git`, `openssl`,
registry access (the locked runtime image is pulled by digest on first use, with retries), a clean
Platform `py3-master` worktree and this Devstack checkout with a clean tracked tree.

```sh
git -C /path/to/platform worktree add --detach /path/to/platform-worktree origin/py3-master
make py313-up RUN_ID=master313r16 LMS_PORT=18000 CMS_PORT=18010 PLATFORM_REPO=/path/to/platform-worktree
```

`py313-up` runs `new_run.py` (run directory under `$BRINGUP_RUNS_ROOT`, default
`~/workspace/hawthorn/py313-runs/<RUN_ID>`; private inputs in `private/` mode 700; first free
`172.30.X.0/24`) and then `bring_up.py`: unit tests, secrets, preflight, export, create, install,
schema, assets, services, heartbeats, course build and seed, superuser, HTTP smoke. It stops at the
first failing stage; per-stage logs and durations are in `<run>/stage-logs/`, the outcome in
`<run>/bring-up-result.json`. Optional variables: `PLATFORM_COMMIT`, `DEVSTACK_REPO`,
`DEVSTACK_COMMIT` (default: each checkout's HEAD), `RUN_ROOT`, `SUBNET`, `RUNTIME_IMAGE`,
`SKIP_UNIT_TESTS=1`.

- URLs: LMS `http://localhost:<LMS_PORT>`, Studio `http://localhost:<CMS_PORT>`.
- Superuser (local devstack only, not a secret): `edx` / `edx@example.com` / `edx`. Override with
  `BRINGUP_DEV_SUPERUSER_USERNAME`, `BRINGUP_DEV_SUPERUSER_EMAIL`, `BRINGUP_DEV_SUPERUSER_PASSWORD`
  in the host environment.
- Run-scoped acceptance identities (staff, learner, ...): `<run>/private/acceptance.json`, mode 600.
- `make lms-shell BRINGUP_CONFIG=<run>/config.json` (also `cms-shell`, `studio-shell`).
- `make py313-status BRINGUP_CONFIG=...` shows container states, ports and heartbeats.
- `make py313-localstack-up BRINGUP_CONFIG=...` starts shared LocalStack on that run's Docker network
  (required before `services` when discovery/xqueue/certs need S3; defaults in the README LocalStack
  section used `DEVSTACK_NETWORK` manually).
- `make py313-destroy BRINGUP_CONFIG=...` is an explicit operator teardown, separate from the replay
  stages (which never clean up): it removes only the containers, volumes and network named in that
  config that carry its `py313.replay.config` ownership label, and keeps the run directory
  (`PURGE_DIR=1` deletes the run's known outputs, `DRY_RUN=1` only reports).

### Runtime image maintenance

The runtime base is the `internal-delivery` stage of `docker/py313/Dockerfile`, published as the
multi-platform (linux/amd64 + linux/arm64) image `ltdps/edxapp:py313-devstack-YYYYMMDD` and locked in
`replay/runtime-image.lock.json` (tag, index digest, per-platform manifest digests, source commit).
Replay configs use `images.runtime = ltdps/edxapp@sha256:<index digest>`; a local `sha256:` image ID
is still accepted. To publish a new image, commit the change, then from a clean tree:

```sh
uv run --no-project --python 3.13 python -B docker/py313/build-runtime-image.py \
  --tag ltdps/edxapp:py313-devstack-YYYYMMDD --context /new/dir
```

The script refuses `latest`/implicit tags, an existing remote tag and a dirty tree, builds from
`git archive HEAD`, pushes with `docker buildx build --push`, reads the pushed index and writes the
lock. Commit the lock in a follow-up commit and update `images.runtime` in
`replay/current-config.example.json`. `--lock-only --source-commit SHA` records an already pushed tag,
`--registry-proxy URL` routes the client-side registry reads through a proxy (polluted DNS), and
`--build-arg` accepts the Debian/PyPI/Node mirror settings.

For current py3-master complete installation and isolated deployment, use the
[explicit replay](probe/startup-20261024-run01/replay/README.md). It consumes the
Platform application/Paver/test locks, the Platform-pinned external sources
(git SHA pins and +hawthorn.1 companions) and ten editables. The older shell/probe commands below are historical
infrastructure tools and do not install that contract.
Once a replay is running, the root `make lms-shell` / `make cms-shell` (alias
`make studio-shell`) open a shell in its runtime; `BRINGUP_CONFIG=/absolute/path/to/config.json` is required.


Reference infrastructure (ops versions) plus a `python:3.13-slim-bookworm` runtime image (pinned by digest). Native on the host architecture; no amd64 emulation. Not a production build contract: the pins in `requirements-infra.txt` are probe versions taken from the ops reference table, not frozen choices; `requirements-native-probe.txt` is unpinned.

```bash
cd docker/py313
make env      # appends missing random passwords to .env (mode 600, git-ignored)
make up       # MySQL 8.4, MongoDB 8.0 (auth on), RabbitMQ 4.3, Memcached 1.6, Valkey 8.1, Elasticsearch 8.19
make build    # runtime image (smoke) and dev image (compiler toolchain); Debian/PyPI mirrors are build args
make smoke    # client-to-service checks with assertions; uses a throwaway MySQL database and cleans up
make rmq-matrix  # Celery 5.6 pidbox matrix against a default-policy RabbitMQ 4.3 control broker
make shell PLATFORM_DIR=/path/to/platform-worktree
make venv-reset  # drop the named venv volume used by `make shell`
make destroy  # stop and delete volumes
```

`make shell` refuses a main checkout (use `git worktree add`; override with `ALLOW_MAIN_CHECKOUT=1`) and mounts `/opt/venv` from the named volume `py313_venv`, so packages installed there survive `--rm`. The volume is seeded from the dev image on first use; run `make venv-reset` after rebuilding the image. `PIP_INDEX_URL` is passed at run time, not baked into the image.

Entering the environment (run `make` on the host, not inside a container):

```bash
# plain Python 3.13, no platform code, packages are lost on exit
docker run --rm -it --network py313_default --env-file .env ltdps/edxapp:py313-local bash
# dev shell with a platform worktree and a persistent venv
make shell PLATFORM_DIR=/path/to/platform-worktree
```

Service hostnames inside the network are `mysql`, `mongo`, `rabbitmq`, `memcached`, `valkey`, `elasticsearch`; credentials come from `.env` via `--env-file`.

Host ports (127.0.0.1 only): MySQL 13306, MongoDB 27117, RabbitMQ 15673 (management 15674), Memcached 11311, Valkey 16379, Elasticsearch 19200.

RabbitMQ 4.3 denies non-exclusive transient queues by default; `rabbitmq/20-permit-transient-nonexcl.conf` re-enables them for Celery's pidbox queues. The `noperm` compose profile starts a default-policy broker for the control experiment.

## Optional: course-discovery sidecar

`mode: "py313, optional"`. A run with `discovery_repo` also gets one course-discovery
container on the same network. It reuses that run's MySQL (its own database) and memcached,
so enabling it costs one container and no extra infrastructure. Runs created without
`discovery_repo` keep their config hash and are unaffected.

```sh
make py313-build-discovery DISCOVERY_REPO=/path/to/discovery
make py313-dev-up ... DISCOVERY_REPO=/path/to/discovery \
  DISCOVERY_IMAGE=ltdps/discovery:py313-local DISCOVERY_PORT=18381
```

`py313-dev-up` builds a **missing tag** itself, from `DISCOVERY_REPO`, so the explicit
`py313-build-discovery` above is only needed when it is absent from this checkout, or to rebuild
on purpose. A `DISCOVERY_IMAGE` given as `repo@sha256:<digest>` is never built: it is a published
reference, pulled by `preflight` like the platform runtime image. `py313-up`, the canonical
non-development path, never builds — it fails instead, naming the command to run.

`py313-start` / `py313-stop` / `py313-restart` / `py313-destroy` cover discovery
automatically: `lifecycle.py` enumerates it when the config carries `discovery_repo`. The
discovery-only commands are `py313-shell-discovery`, `py313-status-discovery` (exits non-zero
unless the container runs and `/health/` returns 200) and `py313-update-db-discovery`.

### Two halves of the contract, and neither is optional

Discovery only reads courses when both of these exist:

| Row | Written by | Why it is needed |
| --- | --- | --- |
| `oauth2_provider.Application` (LMS database) | Platform `ci/py313/bringup/seed_discovery_oauth_app.py`, run during the `schema` stage | Discovery authenticates to the LMS with the OAuth2 client-credentials grant |
| `django_site` + `core_partner` (discovery database) | `discovery.py seed()` -> discovery's `ci/py313/seed_sites_and_partners.py` | `refresh_course_metadata` raises `CommandError` on an empty `django_site`; `core_partner` is the org-ownership backbone |

The DOT credentials are derived per run from that run's startup secret
(`core.discovery_oidc_credentials`) rather than stored in the config: they stay unique per
run, never appear in a committed file, and adding them would otherwise change the config
hash of every run created before discovery existed. `seed()` writes the **in-network** LMS
address (`<run>-runtime:18000`) as `django_site.domain`, because discovery runs in a
different container than the LMS; the host loopback port is unusable there.

### Merge order with course-discovery

The discovery half of this contract is split across two repositories, and the two halves are
only consistent together:

| Change | Lives in |
| --- | --- |
| `settings.py313` raises unless `DISCOVERY_LOCAL_RUN=1` | discovery |
| `core.discovery_environment()` writes `DISCOVERY_LOCAL_RUN=1` | this repository |
| Lock paths carry `@COMPANIONS_DIR@`; `materialize-lock.py` resolves them | discovery |
| `discovery.py install()` invokes the materializer and then runs `uv pip sync` | this repository |

Neither side is safe on its own, so the order is a preference rather than a guarantee: merge
them together, and do not run a bring-up between the two merges.

* This repository alone: `install()` runs `<discovery>/ci/py313/materialize-lock.py`, which the
  un-merged discovery checkout does not have, so the discovery `install` stage fails on a
  missing file.
* Discovery alone: `settings.py313` refuses to import until something exports
  `DISCOVERY_LOCAL_RUN`, and its lock names `@COMPANIONS_DIR@`, which the un-merged replay
  passes straight to `pip`. The `check` and `install` stages both fail.
* Discovery first, then this repository: the same two failures, in the same stages, for the
  length of the window. The only reason to prefer it is that a discovery change on its own
  never breaks a non-discovery deployment.

### Local-only trust shortcuts

Discovery verifies the LMS's HS256 JWTs with the run's startup secret and connects to MySQL as the
run's `edxapp` user. Both keep a local run to one container and one secret set; neither belongs in a
shared or long-lived environment, which should use its own signing key and a dedicated database user.

### Token type

The platform LMS resolves a `Bearer` token by `sha256(token)` against
`oauth2_provider.AccessToken.token_checksum`. The opaque token from a `token_type=Bearer`
request therefore authenticates, while the JWT from `token_type=JWT` is rejected with
`token_nonexistent`. Discovery's `course_discovery/settings/py313.py` sets
`COURSES_API['TOKEN_TYPE'] = 'Bearer'`; the management-command default stays `JWT`, so no
other deployment changes behaviour.

### Why discovery's release script is not in this repository

`py313-build-discovery` builds the image locally from `DISCOVERY_REPO`. Publishing a
*released* digest works the same way as for the platform image, but the script lives in the
discovery checkout:

```sh
cd <discovery>
uv run --no-project --python 3.13 python -B ci/py313/build-runtime-image.py \
  --tag ltdps/discovery:py313-devstack-YYYYMMDD --context /new/dir
```

Then set `DISCOVERY_IMAGE=ltdps/discovery@sha256:<index digest>` on the run. The script is
function-for-function comparable with `docker/py313/build-runtime-image.py` here, with two
deliberate differences: its stage is `final` (the last stage of discovery's Dockerfile), and
its lock records `source_commit` rather than `devstack_commit` because the image is built from
the discovery repository.

It stays in the discovery repository because every builder here archives its own tree
(`git archive HEAD`) and builds the Dockerfile beside it: this one archives Devstack and builds
`docker/py313/Dockerfile`, `platform/ci/py313/build-app-image.py` archives Platform and builds
`ci/py313/Dockerfile.app`, and discovery's archives discovery and builds `ci/py313/Dockerfile`.
Moving it here would mean archiving a different repository from the one the script lives in,
which breaks the clean-tree guarantee that makes the build reproducible, and would make a
discovery release depend on a Devstack checkout.

## Optional: XQueue sidecar

`mode: "py313, optional"`. A run with `xqueue_repo` also gets one XQueue container on the
same network, which is what the certificates pipeline posts its generation requests to. It
reuses that run's MySQL (its own database) and takes no cache, because `xqueue/settings.py`
declares no `CACHES`; enabling it costs one container and no extra infrastructure. Runs
created without `xqueue_repo` keep their config hash and are unaffected.

```sh
make py313-build-xqueue XQUEUE_REPO=/path/to/xqueue
make py313-dev-up ... XQUEUE_REPO=/path/to/xqueue \
  XQUEUE_IMAGE=ltdps/xqueue:py313-local XQUEUE_PORT=18382
```

`py313-dev-up` builds a **missing tag** itself, from `XQUEUE_REPO`, exactly as it does for
discovery. A `XQUEUE_IMAGE` given as `repo@sha256:<digest>` is never built: it is a published
reference, pulled by `preflight`.

`py313-start` / `py313-stop` / `py313-restart` / `py313-destroy` cover XQueue automatically:
`lifecycle.py` enumerates it when the config carries `xqueue_repo`. The XQueue-only commands
are `py313-shell-xqueue`, `py313-status-xqueue`, `py313-update-db-xqueue`,
`py313-check-xqueue` and `py313-test-xqueue` (`SELECTORS="<paths>"` narrows the last one).

| Item | Value | Why |
| --- | --- | --- |
| Container / volume / database | `<run>-xqueue`, `<run>-xqueue-data`, `xqueue_<run-id>` | Every name carries `run_id`, so `destroy_run.py` removes exactly what this run owns |
| Loopback port | 18382 (discovery is 18381) | Config validation rejects a collision with `lms_port`, `cms_port` or `discovery_port` |
| Network alias | `xqueue` | The LMS addresses it by hostname; an LMS already pointed at an upstream devstack needs no change |
| Settings module | `xqueue.py313` (new, in the XQueue repository) | `xqueue.production` requires a YAML file named by `XQUEUE_CFG`; `xqueue.test_settings` hardcodes `USERS = {"test_user": ...}`, so `manage.py update_users` would ignore the account this run creates |
| Account | one Django user `lms` | The LMS posts with it (`XQUEUE_INTERFACE.django_auth`) and the certificate agent pulls with it (`QUEUE_USER` defaults to `lms`). The password is derived from the run's startup secret (`core.xqueue_django_users`), so a committed config file carries no credential |
| Queues | `certificates`, `test-pull` | The pull queues the production role declares; `certificates` is what the platform's `CERT_QUEUE` names. An empty `XQUEUES` makes every submission fail with "Queue not found" |
| Health | `/xqueue/status/` returns 200 | XQueue has no `/health/` endpoint, and adding one would mean changing the application for the harness |
| Test database | `xqueue_<run-id>_test`, granted up front, pinned through `DB_TEST_NAME` | Django's runner would otherwise create `test_<name>`, and the application account holds no global `CREATE` |

The container layout matches the production role: code at `/edx/app/xqueue/xqueue`, venv at
`/edx/app/xqueue/venvs/xqueue`. That is not cosmetic — `settings.py` computes
`ENV_ROOT = REPO_PATH.parent` and configures a rotating file handler on `<ENV_ROOT>/log` at
import time, so the checkout has to sit *inside* the app root for the log path to match the
directory the image creates. The app root is a volume and therefore starts empty, so
`install()` creates the log directory before any command runs.

### Merge order with the XQueue repository

Two halves, as with discovery:

| Change | Lives in |
| --- | --- |
| `xqueue/py313.py` (the settings module), `DB_TEST_NAME` and `XQUEUE_LOG_DIR` in `test_settings.py` | the XQueue repository |
| `core.XQUEUE_SETTINGS` / `XQUEUE_TEST_SETTINGS`, the environment file and `xqueue.py` | this repository |

Neither half works alone: this sidecar sets `DJANGO_SETTINGS_MODULE=xqueue.py313`, so a run
created before that module exists fails at `schema`.

### Not covered here

The sidecar proves the code runs on Python 3.13 and that the queue round trip works. It does
not stand in for production: MySQL 5.7 -> 8.4 behaviour on the real tables, the five-second
callback timeout, S3 and the production GPG keyring all need their own environment.

## Optional: shared S3 endpoint (LocalStack)

A single LocalStack container provides an S3 endpoint for every module in this stack, so no module
has to run its own. It is a **separate compose project** from the main stack, and that is
deliberate — see "Why it is not in the replay contract" below.

### Endpoints

| From | Endpoint |
| --- | --- |
| The host machine | `http://127.0.0.1:4566` |
| A container on the devstack network | `http://localstack:4566` |

Credentials are the LocalStack defaults — `test` / `test` — with region `us-east-1`.

The `localstack` alias on the devstack network exists because the container name is
`py313.localstack`, and Docker's embedded DNS resolves container names literally: a bare
`localstack` would not resolve from another container.

### Commands

```bash
# start
docker compose -f docker/py313/localstack/docker-compose.yml up -d

# status
docker inspect py313.localstack --format '{{.State.Health.Status}}'

# stop, keep the volume
docker compose -f docker/py313/localstack/docker-compose.yml down

# stop and drop the data
docker compose -f docker/py313/localstack/docker-compose.yml down -v

# verify the image digest still matches the reviewed value
uv run --no-project --python 3.13 python -B docker/py313/localstack/check_digest.py
```

The devstack network it attaches to defaults to `dev313-network`, which is the run id in
`py313-runs/dev313/config.json`. For a different run, set `DEVSTACK_NETWORK`:

```bash
DEVSTACK_NETWORK=dev314-network docker compose -f docker/py313/localstack/docker-compose.yml up -d
```

### Buckets

Created by `localstack/buckets.sh` on every start, namespaced by module so two modules cannot
overwrite or delete each other's objects:

| Module | Buckets |
| --- | --- |
| VEDA | `veda-upload`, `veda-hotstore`, `veda-deliverable`, `veda-images`, `veda-transcripts` |
| platform video ingest | `platform-videos` |
| certificates | `certs` |

The script uses `head-bucket` before `mb`, so restarting the container re-runs it without failing.

`platform-videos` CORS allows browser uploads from the LMS and Studio host ports. The hook reads
`LMS_PORT` and `CMS_PORT` (defaults `18000` / `18010`). When `py313-up` uses other ports, start or
restart LocalStack with the same values so CORS matches, for example:

```bash
LMS_PORT=18240 CMS_PORT=18250 docker compose -f docker/py313/localstack/docker-compose.yml up -d
```

LocalStack is one shared container per host, so CORS reflects the ports passed at its last start —
not per run.

### What each module must set

| Variable | Value | Note |
| --- | --- | --- |
| `AWS_ENDPOINT_URL_S3` | `http://localstack:4566` | Read by **botocore**; boto3 picks it up with no code change |
| `AWS_ACCESS_KEY_ID` | `test` | |
| `AWS_SECRET_ACCESS_KEY` | `test` | |
| `AWS_DEFAULT_REGION` | `us-east-1` | |

**boto2 does not read `AWS_ENDPOINT_URL_S3`.** Nothing in this stack uses boto2 any more —
`edx-certificates` moved to boto3 during the Python 3.13 port — but if a module is ever added on
boto2, it must pass `host`, `port`, `is_secure` and `OrdinaryCallingFormat()` explicitly. `boto3`
works through the environment variable alone.

For certificates specifically, `settings.CERT_AWS_ENDPOINT` is the switch. The replay writes it, with
the credential pair and region, into the run's `auth.json` (that is the file `settings.py` reads it
from), and writes `CERT_BUCKET=certs` and a host-side `http://127.0.0.1:4566/certs` download URL into
`env.json`. Its default is `None`, which is boto3's "use the real AWS endpoint", so a Stage or
Production deployment, which never sets it, uploads to S3 and behaviour is unchanged.

LocalStack is still not started by a run. `certs.py services` asks for the `certs` bucket from inside
the certificates container first and stops with the command to start it when it does not answer.
`new_run.py` records the XQueue and certificates checkouts' commits (`xqueue_commit`, `certs_commit`)
and, like the platform, refuses a dirty tracked tree.

### boto3 1.34+ checksums versus LocalStack 3.8

boto3 adds a CRC32 checksum to every request by default from 1.34 onward. LocalStack 3.8 rejects
that on `UploadPart`:

```
InvalidRequest: Checksum Type mismatch occurred, expected checksum Type: null,
                actual checksum Type: crc32
```

Real S3 accepts it. `gen_cert._s3_client()` therefore passes
`config=Config(request_checksum_calculation='when_required')`, which restores the pre-1.34
behaviour. Any other module that uploads multi-part data to this endpoint needs the same setting.

### Sharing one endpoint between modules

The container is reachable two ways, and which one a module uses depends on its network:

| From | `localstack:4566` | `host.docker.internal:4566` |
| --- | --- | --- |
| A container on `dev313-network` (runtime, certs, xqueue, discovery) | **works** — verified 200 | works |
| A container on any other network, e.g. the `veda-py313` project | **no** — the name does not resolve | **works** — verified 200 |
| The host | `127.0.0.1:4566` | n/a |

The alias exists only on `dev313-network` because that is the network this compose project attaches
to. A module in a different compose project either joins `dev313-network`, or addresses the host
port. For a module in another project on Linux, `host.docker.internal` needs
`--add-host host.docker.internal:host-gateway`; Docker Desktop provides it already.

Verified reachable, and therefore sharing one instance today:

| Container | Endpoint used | Result |
| --- | --- | --- |
| `dev313-runtime` | `http://localstack:4566` | 200 |
| `dev313-certs` | `http://localstack:4566` | 200 |
| `dev313-xqueue` | `http://localstack:4566` | 200 |
| `dev313-discovery` | `http://localstack:4566` | 200 |
| a container on an unrelated network | `http://host.docker.internal:4566` | 200 |

All seven buckets coexist in the one instance, which is what lets the certificate path and VEDA
write to the same server without either having to know about the other — they only share the
endpoint and the credential pair, and the bucket namespaces keep their objects apart.

### What LocalStack actually is

Useful to know before debugging it, because two of the behaviours below are not obvious from the
outside.

| Property | Value |
| --- | --- |
| Implementation language | **Python 3.11** (`localstack-core` 3.8.1) |
| Base image | Debian 12 (bookworm) |
| HTTP server | Twisted 24.3.0 (`localstack-twisted` fork) |
| Process model | one Python process: `localstack-supervisor` then `localstack.runtime.main` |
| Bundled JDK / Node | OpenJDK 11, Node 18 — used by other AWS services, **not** by S3 |
| Image size | 1.29 GB |
| Memory in use, `SERVICES=s3` | **~140 MiB** measured, at 0.08% CPU idle |

The 1.29 GB is disk; the running cost is about 140 MiB, which is less than any other container in
this stack.

**S3 is a first-party Python implementation, not moto.** 3.8 ships two providers:

```
localstack/services/s3/provider.py         the native one, in use
localstack/services/s3/legacy/provider.py  the older moto-backed one
```

`config.LEGACY_V2_S3_PROVIDER` is `False`, so the native ~4,000-line provider serves requests.
`moto-ext` is installed but only consulted for a few edge cases such as `RestoreRequest` field
parsing. This matters in practice: the native provider is stricter about request checksums than
moto was, which is the origin of the `UploadPart` failure documented above.

### Why 3.8 and not 4.x

**4.x requires `LOCALSTACK_AUTH_TOKEN`; 3.8 does not.** 3.8 is the last release line that runs
fully without an account, which is what a development stack with no external credentials needs.
This is also why the image is pinned to a specific digest rather than tracking `latest` — an
upgrade to 4.x would silently start failing health checks with an auth error.

### Persistence does not work on community 3.8.1 — measured

`PERSISTENCE=1` is set and `/var/lib/localstack` is a named volume, but on the community edition of
3.8.1 the S3 objects are still held in memory: an object survives `docker compose up -d` on a running
container but is **gone after `docker compose restart`**. Measured, not assumed:

| Step | Result |
| --- | --- |
| upload an object, `awslocal s3 ls s3://certs/` | present |
| `docker restart py313.localstack`, wait for healthy | — |
| `awslocal s3 ls s3://certs/` | **empty** |

The volume does persist, so buckets are recreated by the init hook and any future LocalStack release
that writes S3 state to disk will start working without a compose change. Treat this endpoint as
**ephemeral**: re-upload whatever a test needs after a restart. Nothing in the devstack depends on
S3 data outliving the container.

The mechanism, confirmed rather than inferred from the settings: after uploading an object, a search
of the volume for it finds nothing.

```console
$ docker exec py313.localstack awslocal s3 cp /tmp/d.txt s3://certs/disk-probe.txt
$ docker exec py313.localstack find /var/lib/localstack -name '*disk-probe*'
                                  # no output — the object is only in process memory
$ docker exec py313.localstack ls -la /var/lib/localstack/state/
                                  # exists, empty
```

So `PERSISTENCE=1` gets as far as creating the `state/` directory, but the native S3 provider of
this release does not write object data there.

### Why it is not in the replay contract

`docker/py313/probe/.../replay/core.py` requires every service it manages to be pinned to an **OCI
image index** and to be named with the run id. LocalStack publishes a **Docker manifest list**
(`application/vnd.docker.distribution.manifest.list.v2+json`) for every tag, including 3.8, 3.8.1 and
4.0, and `core.py:219` rejects anything that is not an OCI index. A run-scoped name would also give
each run its own container and its own empty volume, which defeats the point of a shared endpoint.

Rather than weaken that gate, this service lives outside it, and `check_digest.py` supplies the same
discipline: the compose file must reference the image by digest, the digest must equal the value
resolved with `docker buildx imagetools inspect`, and both platform manifests must still be published
under it. Nothing here is ever deployed outside development.

## Optional: VEDA video-pipeline sidecar

The VEDA video pipeline (ingest → encode → deliver → VAL) is a **compose stack of its own**, not a
single container: it carries its own MySQL and RabbitMQ, mirroring the production topology. The
sidecar therefore does not use the replay `docker run` contract at all — `replay/veda.py` generates
a run-scoped compose override, `instance_config.lms.yaml`, and `veda-compose.lms.yml` under the run's
`private/` directory (the shared `veda_repo` checkout is never written), uses the pipeline repo's
`docker/py313` base `docker-compose.yml`, and drives the stack through `docker compose -p <run>-veda`.

### Enabling

```bash
SKIP_UNIT_TESTS=1 make py313-dev-up ... VEDA_REPO=/path/to/edx-video-pipeline [VEDA_PORT=18400] \
  [VEDA_WORKER_REPO=/path/to/edx-video-worker]   # default: beside VEDA_REPO
```

`py313-dev-up` forwards `VEDA_REPO`, `VEDA_PORT`, and `VEDA_WORKER_REPO` to `py313-up`
(the inner `make` call previously omitted them). Start the shared LocalStack once per host
(`docker compose -f docker/py313/localstack/docker-compose.yml up -d`), then attach it to the
run network before certs/VEDA start — see **LocalStack on the devstack network** above and
`triboo-doc` `veda-py313-upgrade-2026-11-25.md` §2026-12-18.

`VEDA_REPO` must be a **clean** checkout of the pipeline's `py3-master` (the commit is recorded in
the run config). Host ports are run-scoped: `veda_port` (veda-web, default 18400) through
`veda_port+3` (RabbitMQ management), so the stack never clashes with the standalone `veda-py313`
compose project or the run's own 18xxx ports.

### What bring-up does

1. **schema stage** — for every run, the LMS schema phase seeds **edxval `Profile` rows** once via
   `/startup/seed_edxval_profiles.py` (evidence label `edxval-profiles`; requires platform
   [PR #2542](https://github.com/Learningtribes/platform/pull/2542) on `PLATFORM_REPO`). When
   `veda_repo` is set, the same phase also records the **VAL OAuth application** and service user
   (`veda.schema` → `seed-veda-val-app` only — no second profile seed).
2. **services stage** — requires the shared LocalStack to be attached to the run's network
   (the buckets `veda-*` and `platform-videos` are pre-created by its init hook), generates under
   `private/`: `instance_config.lms.yaml` (VAL pointed at the run's LMS container; internal hosts
   rewritten to the run-scoped container names, because the bare compose service names
   `mysql`/`rabbitmq` resolve to the **run's own** infrastructure on the shared network),
   `veda-compose.lms.yml` (pipeline `docker-compose.lms.yml` with an absolute bind mount to that
   file), and `veda-compose.override.yml` (container names + the `py313.replay.config` ownership
   label), then brings the six services up and waits for the veda-web heartbeat.

### Commands

```bash
make py313-status-veda    # container states + heartbeat (exit 1 when down)
make py313-up-veda        # (re)generate configs and bring the stack up; BUILD=1 rebuilds images
make py313-stop-veda      # compose stop; data volumes stay
make py313-destroy-veda   # compose down -v; containers, volumes and the project network
make py313-shell-veda     # shell in veda-web (/edx/app/veda-pipeline)
make py313-logs-veda      # follow all six services
```

`make py313-destroy` removes the stack through the same label checks as everything else the run
owns. `py313-start`/`py313-stop` (lifecycle) deliberately do not touch VEDA: their one-container
sidecar contract cannot express a six-service stack with dependency ordering.

### Notes

- The encode image is `linux/amd64`; on Apple Silicon it runs under emulation and the first
  `--build` is slow.
- Studio upload end-to-end needs platform [PR #2542](https://github.com/Learningtribes/platform/pull/2542)
  on `PLATFORM_REPO` (edxval profile seed script, LocalStack `AWS_ENDPOINT_URL_S3` / presign host
  split, Studio `/videos/` JSON). Or exercise ingest directly against the S3 prefix without Studio.
- The standalone `veda-py313` stack (pipeline `docker/py313` README) and a run-attached stack can
  run at the same time, but **two ingest daemons then poll the same bucket prefix** — stop one
  before uploading test videos.
