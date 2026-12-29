########################################################################################################################
#
# When adding a new target:
#   - If you are adding a new service make sure the dev.reset target will fully reset said service.
#
########################################################################################################################
.DEFAULT_GOAL := help
.PHONY: requirements

DEVSTACK_WORKSPACE ?= $(shell pwd)/..

OS := $(shell uname)

COMPOSE_PROJECT_NAME=devstack

export DEVSTACK_WORKSPACE
export COMPOSE_PROJECT_NAME

# Python 3.13 is the only supported runtime. `make py313-dev-up` creates one fixed development environment and every
# py313-* / *-shell target defaults to it, so no arguments are needed. Set BRINGUP_CONFIG to address another run
# (for example a frozen-snapshot acceptance run created by py313-up).
BRINGUP_REPLAY := docker/py313/probe/startup-20261024-run01/replay
BRINGUP_PYTHON := uv run --no-project --python 3.13 python -B
BRINGUP_DEV_RUN_ID ?= dev313
BRINGUP_RUNS_ROOT ?= $(HOME)/workspace/hawthorn/py313-runs
BRINGUP_CONFIG ?= $(BRINGUP_RUNS_ROOT)/$(BRINGUP_DEV_RUN_ID)/config.json
DISCOVERY_IMAGE ?= ltdps/discovery:py313-local
XQUEUE_IMAGE ?= ltdps/xqueue:py313-local
CERTS_IMAGE ?= ltdps/certs:py313-local
export BRINGUP_RUNS_ROOT
define py313_require_config
	@test -f "$(BRINGUP_CONFIG)" || { echo "No environment at $(BRINGUP_CONFIG); create it with: make py313-dev-up" >&2; exit 1; }
endef
define py313_shell
	$(py313_require_config)
	@$(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/shell.py --config "$(BRINGUP_CONFIG)" $(1)
endef
define py313_require_new_run
	@test -n "$(RUN_ID)" -a -n "$(LMS_PORT)" -a -n "$(CMS_PORT)" -a -n "$(PLATFORM_REPO)" -a -n "$(THEME_REPO)" || { \
	  echo "RUN_ID, LMS_PORT, CMS_PORT, PLATFORM_REPO and THEME_REPO (a triboo-theme checkout) are required (optional: PLATFORM_COMMIT DEVSTACK_REPO DEVSTACK_COMMIT RUN_ROOT SUBNET RUNTIME_IMAGE DISCOVERY_REPO DISCOVERY_IMAGE DISCOVERY_PORT XQUEUE_REPO XQUEUE_IMAGE XQUEUE_PORT CERTS_REPO CERTS_IMAGE CERTS_PORT CERTS_KEY_ID VEDA_REPO VEDA_PORT VEDA_WORKER_REPO)" >&2; exit 1; }
endef
BRINGUP_NEW_RUN_ARGS = --run-id "$(RUN_ID)" --lms-port "$(LMS_PORT)" --cms-port "$(CMS_PORT)" \
  --platform-repo "$(PLATFORM_REPO)" $(if $(PLATFORM_COMMIT),--platform-commit "$(PLATFORM_COMMIT)") \
  $(if $(DEVSTACK_REPO),--devstack-repo "$(DEVSTACK_REPO)") $(if $(DEVSTACK_COMMIT),--devstack-commit "$(DEVSTACK_COMMIT)") \
  $(if $(RUN_ROOT),--root "$(RUN_ROOT)") $(if $(SUBNET),--subnet "$(SUBNET)") \
  $(if $(RUNTIME_IMAGE),--runtime-image "$(RUNTIME_IMAGE)") $(if $(LIVE_PLATFORM),--live-platform) \
  $(if $(THEME_REPO),--theme-repo "$(THEME_REPO)") \
  $(if $(DISCOVERY_REPO),--discovery-repo "$(DISCOVERY_REPO)") \
  $(if $(DISCOVERY_IMAGE),--discovery-image "$(DISCOVERY_IMAGE)") \
  $(if $(DISCOVERY_PORT),--discovery-port "$(DISCOVERY_PORT)") \
  $(if $(XQUEUE_REPO),--xqueue-repo "$(XQUEUE_REPO)") \
  $(if $(XQUEUE_IMAGE),--xqueue-image "$(XQUEUE_IMAGE)") \
  $(if $(XQUEUE_PORT),--xqueue-port "$(XQUEUE_PORT)") \
  $(if $(CERTS_REPO),--certs-repo "$(CERTS_REPO)") \
  $(if $(CERTS_IMAGE),--certs-image "$(CERTS_IMAGE)") \
  $(if $(CERTS_PORT),--certs-port "$(CERTS_PORT)") \
  $(if $(CERTS_KEY_ID),--certs-key-id "$(CERTS_KEY_ID)") \
  $(if $(VEDA_REPO),--veda-repo "$(VEDA_REPO)") \
  $(if $(VEDA_PORT),--veda-port "$(VEDA_PORT)") \
  $(if $(VEDA_WORKER_REPO),--veda-worker-repo "$(VEDA_WORKER_REPO)")

include *.mk

# Generates a help message. Borrowed from https://github.com/pydanny/cookiecutter-djangopackage.
help: ## Display this help message
	@echo "Please use \`make <target>' where <target> is one of"
	@perl -nle'print $& if m{^[\.a-zA-Z0-9_-]+:.*?## .*$$}' $(MAKEFILE_LIST) | sort | awk 'BEGIN {FS = ":.*?## "}; {printf "\033[36m  %-25s\033[0m %s\n", $$1, $$2}'

requirements: ## Install requirements
	pip install -r requirements/base.txt

upgrade: ## Upgrade requirements with pip-tools
	pip install -qr requirements/pip-tools.txt
	pip-compile --upgrade -o requirements/pip-tools.txt requirements/pip-tools.in
	pip-compile --upgrade -o requirements/base.txt requirements/base.in
	bash post-pip-compile.sh \
		requirements/pip-tools.txt \
		requirements/base.txt \

dev.checkout: ## Check out "openedx-release/$OPENEDX_RELEASE" in each repo if set, "master" otherwise
	./repo.sh checkout

dev.clone: ## Clone service repos to the parent directory
	./repo.sh clone

dev.provision.run: ## Provision all services with local mounted directories
	DOCKER_COMPOSE_FILES="-f docker-compose.yml -f docker-compose-host.yml" ./provision.sh

dev.provision: | check-memory dev.clone dev.provision.run stop ## Provision dev environment with all services stopped

dev.provision.xqueue: | check-memory dev.provision.xqueue.run stop stop.xqueue

dev.provision.xqueue.run:
	DOCKER_COMPOSE_FILES="-f docker-compose.yml -f docker-compose-xqueue.yml" ./provision-xqueue.sh

dev.reset: | down dev.repo.reset pull dev.up static update-db ## Attempts to reset the local devstack to a the master working state

dev.status: ## Prints the status of all git repositories
	./repo.sh status

dev.repo.reset: ## Attempts to reset the local repo checkouts to the master working state
	./repo.sh reset

dev.up: | check-memory ## Bring up all services with host volumes
	docker-compose -f docker-compose.yml -f docker-compose-host.yml up -d
	@# Comment out this next line if you want to save some time and don't care about catalog programs
	./programs/provision.sh cache >/dev/null

dev.up.watchers: | check-memory ## Bring up asset watcher containers
	docker-compose -f docker-compose-watchers.yml up -d

dev.up.xqueue: | check-memory ## Bring up xqueue, assumes you already have lms running
	docker-compose -f docker-compose.yml -f docker-compose-xqueue.yml -f docker-compose-host.yml up -d

dev.up.all: | dev.up dev.up.watchers ## Bring up all services with host volumes, including watchers

dev.sync.daemon.start: ## Start the docker-sycn daemon
	docker-sync start

dev.sync.provision: | dev.sync.daemon.start dev.provision ## Provision with docker-sync enabled

dev.sync.requirements: ## Install requirements
	gem install docker-sync

dev.sync.up: dev.sync.daemon.start ## Bring up all services with docker-sync enabled
	docker-compose -f docker-compose.yml -f docker-compose-sync.yml up -d

provision: | dev.provision ## This command will be deprecated in a future release, use dev.provision
	echo "\033[0;31mThis command will be deprecated in a future release, use dev.provision\033[0m"

stop: ## Stop all services
	(test -d .docker-sync && docker-sync stop) || true ## Ignore failure here
	docker-compose stop

stop.watchers: ## Stop asset watchers
	docker-compose -f docker-compose-watchers.yml stop

stop.all: | stop.analytics_pipeline stop stop.watchers ## Stop all containers, including asset watchers

stop.xqueue:
	docker-compose -f docker-compose-xqueue.yml stop

down: ## Remove all service containers and networks
	(test -d .docker-sync && docker-sync clean) || true ## Ignore failure here
	docker-compose -f docker-compose.yml -f docker-compose-watchers.yml -f docker-compose-xqueue.yml -f docker-compose-analytics-pipeline.yml down

destroy: ## Remove all devstack-related containers, networks, and volumes
	./destroy.sh

logs: ## View logs from containers running in detached mode
	docker-compose -f docker-compose.yml -f docker-compose-analytics-pipeline.yml logs -f

%-logs: ## View the logs of the specified service container
	docker-compose -f docker-compose.yml -f docker-compose-analytics-pipeline.yml logs -f --tail=500 $*

xqueue-logs: ## View logs from containers running in detached mode
	docker-compose -f docker-compose-xqueue.yml logs -f xqueue

xqueue_consumer-logs: ## View logs from containers running in detached mode
	docker-compose -f docker-compose-xqueue.yml logs -f xqueue_consumer

pull: ## Update Docker images
	docker-compose pull --parallel

pull.xqueue: ## Update XQueue Docker images
	docker-compose -f docker-compose-xqueue.yml pull --parallel

validate: ## Validate the devstack configuration
	docker-compose config

backup: ## Write all data volumes to the host.
	docker run --rm --volumes-from edx.devstack.mysql -v $$(pwd)/.dev/backups:/backup debian:jessie tar zcvf /backup/mysql.tar.gz /var/lib/mysql
	docker run --rm --volumes-from edx.devstack.mongo -v $$(pwd)/.dev/backups:/backup debian:jessie tar zcvf /backup/mongo.tar.gz /data/db
	docker run --rm --volumes-from edx.devstack.elasticsearch -v $$(pwd)/.dev/backups:/backup debian:jessie tar zcvf /backup/elasticsearch.tar.gz /usr/share/elasticsearch/data

restore:  ## Restore all data volumes from the host. WARNING: THIS WILL OVERWRITE ALL EXISTING DATA!
	docker run --rm --volumes-from edx.devstack.mysql -v $$(pwd)/.dev/backups:/backup debian:jessie tar zxvf /backup/mysql.tar.gz
	docker run --rm --volumes-from edx.devstack.mongo -v $$(pwd)/.dev/backups:/backup debian:jessie tar zxvf /backup/mongo.tar.gz
	docker run --rm --volumes-from edx.devstack.elasticsearch -v $$(pwd)/.dev/backups:/backup debian:jessie tar zxvf /backup/elasticsearch.tar.gz

# TODO: Print out help for this target. Even better if we can iterate over the
# services in docker-compose.yml, and print the actual service names.
%-shell: ## Run a shell on the specified service container
	docker exec -it edx.devstack.$* /bin/bash

credentials-shell:
	docker exec -it edx.devstack.credentials env TERM=$(TERM) bash -c 'source /edx/app/credentials/credentials_env && cd /edx/app/credentials/credentials && /bin/bash'

discovery-shell: ## Run a shell on the discovery container
	docker exec -it edx.devstack.discovery env TERM=$(TERM) /edx/app/discovery/devstack.sh open

ecommerce-shell: ## Run a shell on the ecommerce container
	docker exec -it edx.devstack.ecommerce env TERM=$(TERM) /edx/app/ecommerce/devstack.sh open

e2e-shell: ## Start the end-to-end tests container with a shell
	docker run -it --network=devstack_default -v ${DEVSTACK_WORKSPACE}/edx-e2e-tests:/edx-e2e-tests -v ${DEVSTACK_WORKSPACE}/platform:/edx-e2e-tests/lib/edx-platform --env-file ${DEVSTACK_WORKSPACE}/edx-e2e-tests/devstack_env edxops/e2e env TERM=$(TERM) bash

%-update-db: ## Run migrations for the specified service container
	docker exec -t edx.devstack.$* bash -c 'source /edx/app/$*/$*_env && cd /edx/app/$*/$*/ && make migrate'

studio-update-db: ## Run migrations for the Studio container
	docker exec -t edx.devstack.studio bash -c 'source /edx/app/edxapp/edxapp_env && cd /edx/app/edxapp/edx-platform/ && paver update_db'

lms-update-db: ## Run migrations LMS container
	docker exec -t edx.devstack.lms bash -c 'source /edx/app/edxapp/edxapp_env && cd /edx/app/edxapp/edx-platform/ && paver update_db'

update-db: | studio-update-db lms-update-db discovery-update-db ecommerce-update-db credentials-update-db ## Run the migrations for all services

lms-shell: ## Open a shell in the development runtime with LMS settings (no arguments)
	$(call py313_shell,lms)

cms-shell: ## Open a shell in the development runtime with CMS settings (no arguments)
	$(call py313_shell,cms)

py313-build-discovery: ## Build the course-discovery runtime image locally (DISCOVERY_REPO=<checkout>; DEBIAN_MIRROR/DEBIAN_SECURITY_MIRROR/NODE_DIST_URL override the Dockerfile defaults)
	@test -n "$(DISCOVERY_REPO)" || { echo "set DISCOVERY_REPO to a course-discovery checkout" >&2; exit 2; }
	@test -f "$(DISCOVERY_REPO)/ci/py313/Dockerfile" || { echo "no ci/py313/Dockerfile in $(DISCOVERY_REPO)" >&2; exit 2; }
	docker build -f "$(DISCOVERY_REPO)/ci/py313/Dockerfile" -t "$(DISCOVERY_IMAGE)" \
	  $(if $(DEBIAN_MIRROR),--build-arg DEBIAN_MIRROR="$(DEBIAN_MIRROR)") \
	  $(if $(DEBIAN_SECURITY_MIRROR),--build-arg DEBIAN_SECURITY_MIRROR="$(DEBIAN_SECURITY_MIRROR)") \
	  $(if $(NODE_DIST_URL),--build-arg NODE_DIST_URL="$(NODE_DIST_URL)") \
	  "$(DISCOVERY_REPO)"

py313-shell-discovery: ## Open a shell in the run's course-discovery container (no arguments)
	$(py313_require_config)
	@$(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/shell.py --config "$(BRINGUP_CONFIG)" discovery

py313-status-discovery: ## Show the run's course-discovery container state and /health/ code
	$(py313_require_config)
	@$(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/discovery.py --config "$(BRINGUP_CONFIG)" status

py313-update-db-discovery: ## Run course-discovery migrations in the run's discovery container
	$(py313_require_config)
	@$(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/discovery.py --config "$(BRINGUP_CONFIG)" migrate

py313-check-discovery: ## Run Django's system checks for course-discovery
	$(py313_require_config)
	@$(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/discovery.py --config "$(BRINGUP_CONFIG)" check

py313-test-discovery: ## Run the course-discovery pytest suite against the run's MySQL (SELECTORS="<paths>" to narrow)
	$(py313_require_config)
	@$(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/discovery.py --config "$(BRINGUP_CONFIG)" test $(SELECTORS)

py313-build-xqueue: ## Build the XQueue runtime image locally (XQUEUE_REPO=<checkout>; DEBIAN_MIRROR/DEBIAN_SECURITY_MIRROR override the Dockerfile defaults)
	@test -n "$(XQUEUE_REPO)" || { echo "set XQUEUE_REPO to an xqueue checkout" >&2; exit 2; }
	@test -f "$(XQUEUE_REPO)/ci/py313/Dockerfile" || { echo "no ci/py313/Dockerfile in $(XQUEUE_REPO)" >&2; exit 2; }
	docker build -f "$(XQUEUE_REPO)/ci/py313/Dockerfile" -t "$(XQUEUE_IMAGE)" \
	  $(if $(DEBIAN_MIRROR),--build-arg DEBIAN_MIRROR="$(DEBIAN_MIRROR)") \
	  $(if $(DEBIAN_SECURITY_MIRROR),--build-arg DEBIAN_SECURITY_MIRROR="$(DEBIAN_SECURITY_MIRROR)") \
	  "$(XQUEUE_REPO)"

py313-shell-xqueue: ## Open a shell in the run's XQueue container (no arguments)
	$(py313_require_config)
	@$(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/shell.py --config "$(BRINGUP_CONFIG)" xqueue

py313-status-xqueue: ## Show the run's XQueue container state and /xqueue/status/ code
	$(py313_require_config)
	@$(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/xqueue.py --config "$(BRINGUP_CONFIG)" status

py313-update-db-xqueue: ## Run XQueue migrations in the run's XQueue container
	$(py313_require_config)
	@$(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/xqueue.py --config "$(BRINGUP_CONFIG)" migrate

py313-check-xqueue: ## Run Django's system checks for XQueue
	$(py313_require_config)
	@$(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/xqueue.py --config "$(BRINGUP_CONFIG)" check

py313-test-xqueue: ## Run the XQueue pytest suite against the run's MySQL (SELECTORS="<paths>" to narrow)
	$(py313_require_config)
	@$(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/xqueue.py --config "$(BRINGUP_CONFIG)" test $(SELECTORS)

py313-build-certs: ## Build the certificates-agent image locally (CERTS_REPO=<checkout>; DEBIAN_MIRROR/DEBIAN_SECURITY_MIRROR override the Dockerfile defaults)
	@test -n "$(CERTS_REPO)" || { echo "set CERTS_REPO to an edx-certificates checkout" >&2; exit 2; }
	@test -f "$(CERTS_REPO)/ci/py313/Dockerfile" || { echo "no ci/py313/Dockerfile in $(CERTS_REPO)" >&2; exit 2; }
	docker build -f "$(CERTS_REPO)/ci/py313/Dockerfile" -t "$(CERTS_IMAGE)" \
	  $(if $(DEBIAN_MIRROR),--build-arg DEBIAN_MIRROR="$(DEBIAN_MIRROR)") \
	  $(if $(DEBIAN_SECURITY_MIRROR),--build-arg DEBIAN_SECURITY_MIRROR="$(DEBIAN_SECURITY_MIRROR)") \
	  "$(CERTS_REPO)"

py313-shell-certs: ## Open a shell in the run's certificates-agent container (no arguments)
	$(py313_require_config)
	@$(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/shell.py --config "$(BRINGUP_CONFIG)" certs

py313-status-certs: ## Show the run's certificates container, its agent loop and the download server
	$(py313_require_config)
	@$(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/certs.py --config "$(BRINGUP_CONFIG)" status

py313-check-certs: ## Import the agent on Python 3.13 with this run's settings
	$(py313_require_config)
	@$(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/certs.py --config "$(BRINGUP_CONFIG)" check

py313-test-certs: ## Run the certificates-agent pytest suite (SELECTORS="<paths>" to narrow)
	$(py313_require_config)
	@$(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/certs.py --config "$(BRINGUP_CONFIG)" test $(SELECTORS)

py313-up-veda: ## Bring up (or rebuild with BUILD=1) the run's VEDA video-pipeline stack
	$(py313_require_config)
	@$(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/veda.py --config "$(BRINGUP_CONFIG)" up $(if $(BUILD),--build)

py313-stop-veda: ## Stop the run's VEDA stack (data volumes stay)
	$(py313_require_config)
	@$(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/veda.py --config "$(BRINGUP_CONFIG)" stop

py313-status-veda: ## Show the run's VEDA stack containers and the veda-web heartbeat
	$(py313_require_config)
	@$(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/veda.py --config "$(BRINGUP_CONFIG)" status

py313-destroy-veda: ## Tear down the run's VEDA stack and drop its volumes
	$(py313_require_config)
	@$(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/veda.py --config "$(BRINGUP_CONFIG)" destroy

py313-shell-veda: ## Open a shell in the run's veda-web container
	$(py313_require_config)
	@$(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/veda.py --config "$(BRINGUP_CONFIG)" shell

py313-logs-veda: ## Follow the run's VEDA stack logs
	$(py313_require_config)
	@$(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/veda.py --config "$(BRINGUP_CONFIG)" logs

py313-contract-veda: ## Run VEDA/VAL/S3/queue contract scripts against this run (SKIP_S3=1 SKIP_QUEUE=1 to narrow)
	$(py313_require_config)
	@$(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/contract_veda.py --config "$(BRINGUP_CONFIG)" \
	  $(if $(SKIP_S3),--skip-s3) $(if $(SKIP_QUEUE),--skip-queue)

py313-new-run: ## Create a new Python 3.13 run directory and config; prints the config path (RUN_ID LMS_PORT CMS_PORT PLATFORM_REPO)
	$(py313_require_new_run)
	@$(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/new_run.py $(BRINGUP_NEW_RUN_ARGS)

py313-up: ## Create a run and bring up the complete local LMS/Studio environment (same variables as py313-new-run; SKIP_UNIT_TESTS=1; CAPTURE_POST_ACCEPTANCE=1 appends capture_post_acceptance)
	$(py313_require_new_run)
	@CONFIG=$$($(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/new_run.py $(BRINGUP_NEW_RUN_ARGS)) && \
	  $(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/bring_up.py --config "$$CONFIG" $(if $(SKIP_UNIT_TESTS),--skip-unit-tests) \
	  $(if $(CAPTURE_POST_ACCEPTANCE),--capture-post-acceptance)

py313-dev-up: RUN_ID ?= $(BRINGUP_DEV_RUN_ID)
py313-dev-up: LMS_PORT ?= 18000
py313-dev-up: CMS_PORT ?= 18010
py313-dev-up: PLATFORM_REPO ?= $(DEVSTACK_WORKSPACE)/platform
py313-dev-up: THEME_REPO ?= $(wildcard $(DEVSTACK_WORKSPACE)/src/themes/hawthorn)
py313-dev-up: ## Create the fixed development environment (dev313, LMS 18000, Studio 18010): the sibling platform checkout is bind-mounted read-write, not copied; THEME_REPO=<theme checkout> (default ../src/themes/hawthorn if present) is mounted as theme hawthorn; a missing discovery, xqueue or certs image is built from DISCOVERY_REPO / XQUEUE_REPO / CERTS_REPO
	@if [ -n "$(DISCOVERY_REPO)" ]; then \
	  case "$(DISCOVERY_IMAGE)" in \
	    *@sha256:*) echo "discovery: $(DISCOVERY_IMAGE) is a published digest; preflight pulls it" ;; \
	    *) if docker image inspect "$(DISCOVERY_IMAGE)" >/dev/null 2>&1; then \
	         echo "discovery: image $(DISCOVERY_IMAGE) already present"; \
	       else \
	         echo "discovery: image $(DISCOVERY_IMAGE) is missing; building it from $(DISCOVERY_REPO)"; \
	         $(MAKE) py313-build-discovery DISCOVERY_REPO="$(DISCOVERY_REPO)" DISCOVERY_IMAGE="$(DISCOVERY_IMAGE)" \
	           $(if $(DEBIAN_MIRROR),DEBIAN_MIRROR="$(DEBIAN_MIRROR)") \
	           $(if $(DEBIAN_SECURITY_MIRROR),DEBIAN_SECURITY_MIRROR="$(DEBIAN_SECURITY_MIRROR)") \
	           $(if $(NODE_DIST_URL),NODE_DIST_URL="$(NODE_DIST_URL)") || exit 1; \
	       fi ;; \
	  esac; \
	fi
	@if [ -n "$(XQUEUE_REPO)" ]; then \
	  case "$(XQUEUE_IMAGE)" in \
	    *@sha256:*) echo "xqueue: $(XQUEUE_IMAGE) is a published digest; preflight pulls it" ;; \
	    *) if docker image inspect "$(XQUEUE_IMAGE)" >/dev/null 2>&1; then \
	         echo "xqueue: image $(XQUEUE_IMAGE) already present"; \
	       else \
	         echo "xqueue: image $(XQUEUE_IMAGE) is missing; building it from $(XQUEUE_REPO)"; \
	         $(MAKE) py313-build-xqueue XQUEUE_REPO="$(XQUEUE_REPO)" XQUEUE_IMAGE="$(XQUEUE_IMAGE)" \
	           $(if $(DEBIAN_MIRROR),DEBIAN_MIRROR="$(DEBIAN_MIRROR)") \
	           $(if $(DEBIAN_SECURITY_MIRROR),DEBIAN_SECURITY_MIRROR="$(DEBIAN_SECURITY_MIRROR)") || exit 1; \
	       fi ;; \
	  esac; \
	fi
	@if [ -n "$(CERTS_REPO)" ]; then \
	  case "$(CERTS_IMAGE)" in \
	    *@sha256:*) echo "certs: $(CERTS_IMAGE) is a published digest; preflight pulls it" ;; \
	    *) if docker image inspect "$(CERTS_IMAGE)" >/dev/null 2>&1; then \
	         echo "certs: image $(CERTS_IMAGE) already present"; \
	       else \
	         echo "certs: image $(CERTS_IMAGE) is missing; building it from $(CERTS_REPO)"; \
	         $(MAKE) py313-build-certs CERTS_REPO="$(CERTS_REPO)" CERTS_IMAGE="$(CERTS_IMAGE)" \
	           $(if $(DEBIAN_MIRROR),DEBIAN_MIRROR="$(DEBIAN_MIRROR)") \
	           $(if $(DEBIAN_SECURITY_MIRROR),DEBIAN_SECURITY_MIRROR="$(DEBIAN_SECURITY_MIRROR)") || exit 1; \
	       fi ;; \
	  esac; \
	fi
	$(MAKE) py313-up LIVE_PLATFORM=1 RUN_ID="$(RUN_ID)" LMS_PORT="$(LMS_PORT)" CMS_PORT="$(CMS_PORT)" PLATFORM_REPO="$(PLATFORM_REPO)" THEME_REPO="$(THEME_REPO)" \
	  $(if $(DISCOVERY_REPO),DISCOVERY_REPO="$(DISCOVERY_REPO)") $(if $(DISCOVERY_IMAGE),DISCOVERY_IMAGE="$(DISCOVERY_IMAGE)") \
	  $(if $(DISCOVERY_PORT),DISCOVERY_PORT="$(DISCOVERY_PORT)") \
	  $(if $(XQUEUE_REPO),XQUEUE_REPO="$(XQUEUE_REPO)") $(if $(XQUEUE_IMAGE),XQUEUE_IMAGE="$(XQUEUE_IMAGE)") \
	  $(if $(XQUEUE_PORT),XQUEUE_PORT="$(XQUEUE_PORT)") \
	  $(if $(CERTS_REPO),CERTS_REPO="$(CERTS_REPO)") $(if $(CERTS_IMAGE),CERTS_IMAGE="$(CERTS_IMAGE)") \
	  $(if $(CERTS_PORT),CERTS_PORT="$(CERTS_PORT)") $(if $(CERTS_KEY_ID),CERTS_KEY_ID="$(CERTS_KEY_ID)") \
	  $(if $(VEDA_REPO),VEDA_REPO="$(VEDA_REPO)") $(if $(VEDA_PORT),VEDA_PORT="$(VEDA_PORT)") \
	  $(if $(VEDA_WORKER_REPO),VEDA_WORKER_REPO="$(VEDA_WORKER_REPO)")

py313-restart: ## Restart LMS and Studio of the development environment so they pick up code changes
	$(py313_require_config)
	@$(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/restart.py --config "$(BRINGUP_CONFIG)"

py313-attach-localstack: ## Connect py313.localstack to this run's network if not already attached
	$(py313_require_config)
	@$(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/attach_localstack.py --config "$(BRINGUP_CONFIG)"

py313-capture-post-acceptance: ## Run Gate 3 post-acceptance probes (LABEL_PREFIX=<unique> required; SKIP_SMOKE=1 optional)
	$(py313_require_config)
	@test -n "$(LABEL_PREFIX)" || { echo "set LABEL_PREFIX to a unique evidence label stem" >&2; exit 2; }
	@$(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/capture_post_acceptance.py --config "$(BRINGUP_CONFIG)" \
	  --label-prefix "$(LABEL_PREFIX)" $(if $(SKIP_SMOKE),--skip-smoke)

py313-capture-delivery-restart: ## Rebaseline delivery, restart runtime, verify persistence (LABEL_PREFIX=<unique> required)
	$(py313_require_config)
	@test -n "$(LABEL_PREFIX)" || { echo "set LABEL_PREFIX to a unique evidence label stem" >&2; exit 2; }
	@$(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/capture_delivery_restart_persistence.py --config "$(BRINGUP_CONFIG)" \
	  --label-prefix "$(LABEL_PREFIX)"

py313-sync-startup: ## Copy probe scripts from the Devstack checkout into the runtime /startup (live runs)
	$(py313_require_config)
	@$(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/sync_startup_to_runtime.py --config "$(BRINGUP_CONFIG)"

py313-browser-smoke: ## Minimal Playwright Studio+LMS login smoke (LABEL=<unique> required; needs e2e-browser node_modules)
	$(py313_require_config)
	@test -n "$(LABEL)" || { echo "set LABEL to a unique evidence label" >&2; exit 2; }
	@$(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/capture_browser_smoke.py --config "$(BRINGUP_CONFIG)" --label "$(LABEL)"

py313-rebuild-assets: ## Rebuild XModule + Sass/webpack into the Platform tree (no collectstatic; then py313-restart)
	$(py313_require_config)
	@$(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/rebuild.py --config "$(BRINGUP_CONFIG)" assets

py313-rebuild-translations: ## Recompile locale catalogs + collectstatic (use after .po changes or for collectstatic-only files)
	$(py313_require_config)
	@$(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/rebuild.py --config "$(BRINGUP_CONFIG)" translations

py313-rebuild-all: ## Rebuild assets then translations (repeatable; unlike the one-shot assets bring-up phase)
	$(py313_require_config)
	@$(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/rebuild.py --config "$(BRINGUP_CONFIG)" all

py313-rebuild-npm: ## npm ci only when webpack is missing (does not re-run after package-lock.json changes)
	$(py313_require_config)
	@$(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/rebuild.py --config "$(BRINGUP_CONFIG)" npm

py313-stop: ## Stop every container of the environment without deleting data (reverse of py313-start)
	$(py313_require_config)
	@$(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/lifecycle.py --config "$(BRINGUP_CONFIG)" stop

py313-start: ## Start every stopped container of the environment and re-dispatch LMS/CMS/discovery
	$(py313_require_config)
	@$(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/lifecycle.py --config "$(BRINGUP_CONFIG)" start

py313-shell-lms: ## Shell in the run's runtime with LMS settings (works for any run age)
	$(py313_require_config)
	@$(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/lifecycle.py --config "$(BRINGUP_CONFIG)" --system lms shell

py313-shell-cms: ## Shell in the run's runtime with CMS settings (works for any run age)
	$(py313_require_config)
	@$(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/lifecycle.py --config "$(BRINGUP_CONFIG)" --system cms shell

py313-status: ## Show container states, ports and heartbeats of the development environment
	$(py313_require_config)
	@$(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/status.py --config "$(BRINGUP_CONFIG)"

py313-localstack-up: ## Attach shared LocalStack S3 to this run's Docker network (from BRINGUP_CONFIG network)
	$(py313_require_config)
	@NETWORK=$$($(BRINGUP_PYTHON) -c "import json; print(json.load(open('$(BRINGUP_CONFIG)'))['network'])") && \
	  DEVSTACK_NETWORK="$$NETWORK" docker compose -f docker/py313/localstack/docker-compose.yml up -d

py313-localstack-down: ## Stop shared LocalStack (keeps its volume; down -v drops data)
	docker compose -f docker/py313/localstack/docker-compose.yml down

py313-destroy: ## Remove only the Docker resources owned by the development environment, keep its directory (DRY_RUN=1, PURGE_DIR=1)
	$(py313_require_config)
	@$(BRINGUP_PYTHON) $(BRINGUP_REPLAY)/destroy_run.py --config "$(BRINGUP_CONFIG)" $(if $(DRY_RUN),--dry-run) $(if $(PURGE_DIR),--purge-dir)

lms-watcher-shell: ## Run a shell on the LMS watcher container
	docker exec -it edx.devstack.lms_watcher env TERM=$(TERM) /edx/app/edxapp/devstack.sh open

%-attach: ## Attach to the specified service container process to use the debugger & see logs.
	docker attach edx.devstack.$*

lms-restart: ## Kill the LMS Django development server. The watcher process will restart it.
	docker exec -t edx.devstack.lms bash -c 'kill $$(ps aux | grep "manage.py lms" | egrep -v "while|grep" | awk "{print \$$2}")'

studio-shell: ## Alias of cms-shell
	$(call py313_shell,cms)

studio-watcher-shell: ## Run a shell on the studio watcher container
	docker exec -it edx.devstack.studio_watcher env TERM=$(TERM) /edx/app/edxapp/devstack.sh open

studio-restart: ## Kill the LMS Django development server. The watcher process will restart it.
	docker exec -t edx.devstack.studio bash -c 'kill $$(ps aux | grep "manage.py cms" | egrep -v "while|grep" | awk "{print \$$2}")'

xqueue-shell: ## Run a shell on the XQueue container
	docker exec -it edx.devstack.xqueue env TERM=$(TERM) /edx/app/xqueue/devstack.sh open

xqueue-restart: ## Kill the XQueue development server. The watcher process will restart it.
	docker exec -t edx.devstack.xqueue bash -c 'kill $$(ps aux | grep "manage.py runserver" | egrep -v "while|grep" | awk "{print \$$2}")'

xqueue_consumer-shell: ## Run a shell on the XQueue consumer container
	docker exec -it edx.devstack.xqueue_consumer env TERM=$(TERM) /edx/app/xqueue/devstack.sh open

xqueue_consumer-restart: ## Kill the XQueue development server. The watcher process will restart it.
	docker exec -t edx.devstack.xqueue_consumer bash -c 'kill $$(ps aux | grep "manage.py run_consumer" | egrep -v "while|grep" | awk "{print \$$2}")'

%-static: ## Rebuild static assets for the specified service container
	docker exec -t edx.devstack.$* bash -c 'source /edx/app/$*/$*_env && cd /edx/app/$*/$*/ && make static'

lms-static: ## Rebuild static assets for the LMS container
	docker exec -t edx.devstack.lms bash -c 'source /edx/app/edxapp/edxapp_env && cd /edx/app/edxapp/edx-platform/ && paver update_assets'

studio-static: ## Rebuild static assets for the Studio container
	docker exec -t edx.devstack.studio bash -c 'source /edx/app/edxapp/edxapp_env && cd /edx/app/edxapp/edx-platform/ && paver update_assets'

static: | credentials-static discovery-static ecommerce-static lms-static studio-static ## Rebuild static assets for all service containers

healthchecks: ## Run a curl against all services' healthcheck endpoints to make sure they are up. This will eventually be parameterized
	./healthchecks.sh

e2e-tests: ## Run the end-to-end tests against the service containers
	docker run -t --network=devstack_default -v ${DEVSTACK_WORKSPACE}/edx-e2e-tests:/edx-e2e-tests -v ${DEVSTACK_WORKSPACE}/platform:/edx-e2e-tests/lib/edx-platform --env-file ${DEVSTACK_WORKSPACE}/edx-e2e-tests/devstack_env edxops/e2e env TERM=$(TERM)  bash -c 'paver e2e_test --exclude="whitelabel\|enterprise"'

validate-lms-volume: ## Validate that changes to the local workspace are reflected in the LMS container
	touch $(DEVSTACK_WORKSPACE)/edx-platform/testfile
	docker exec edx.devstack.lms ls /edx/app/edxapp/edx-platform/testfile
	rm $(DEVSTACK_WORKSPACE)/edx-platform/testfile

vnc-passwords: ## Get the VNC passwords for the Chrome and Firefox Selenium containers
	@docker logs edx.devstack.chrome 2>&1 | grep "VNC password" | tail -1
	@docker logs edx.devstack.firefox 2>&1 | grep "VNC password" | tail -1

devpi-password: ## Get the root devpi password for the devpi container
	docker-compose exec devpi bash -c "cat /data/server/.serverpassword"

mysql-shell: ## Run a shell on the mysql container
	docker-compose exec mysql bash

mysql-shell-edxapp: ## Run a mysql shell on the edxapp database
	docker-compose exec mysql bash -c "mysql edxapp"

mongo-shell: ## Run a shell on the mongo container
	docker-compose exec mongo bash

### analytics pipeline commands

dev.provision.analytics_pipeline: | check-memory dev.provision.analytics_pipeline.run stop.analytics_pipeline stop ## Provision analyticstack dev environment with all services stopped

dev.provision.analytics_pipeline.run:
	DOCKER_COMPOSE_FILES="-f docker-compose.yml -f docker-compose-host.yml -f docker-compose-analytics-pipeline.yml" ./provision-analytics-pipeline.sh

analytics-pipeline-shell: ## Run a shell on the analytics pipeline container
	docker exec -it edx.devstack.analytics_pipeline env TERM=$(TERM) /edx/app/analytics_pipeline/devstack.sh open

dev.up.analytics_pipeline: | check-memory ## Bring up analytics pipeline services
	docker-compose -f docker-compose.yml -f docker-compose-analytics-pipeline.yml -f docker-compose-host.yml up -d analyticspipeline

pull.analytics_pipeline: ## Update analytics pipeline docker images
	docker-compose -f docker-compose.yml -f docker-compose-analytics-pipeline.yml pull --parallel

analytics-pipeline-devstack-test: ## Run analytics pipeline tests in travis build
	docker exec -u hadoop -i edx.devstack.analytics_pipeline bash -c 'sudo chown -R hadoop:hadoop /edx/app/analytics_pipeline && source /edx/app/hadoop/.bashrc && make develop-local && make docker-test-acceptance-local ONLY_TESTS=edx.analytics.tasks.tests.acceptance.test_internal_reporting_database && make docker-test-acceptance-local ONLY_TESTS=edx.analytics.tasks.tests.acceptance.test_user_activity'

stop.analytics_pipeline: ## Stop analytics pipeline services
	docker-compose -f docker-compose.yml -f docker-compose-analytics-pipeline.yml stop
	docker-compose up -d mysql      ## restart mysql as other containers need it

hadoop-application-logs-%: ## View hadoop logs by application Id
	docker exec -it edx.devstack.analytics_pipeline.nodemanager yarn logs -applicationId $*

# Provisions studio, ecommerce, and marketing with course(s) in test-course.json
# Modify test-course.json before running this make target to generate a custom course
create-test-course: ## NOTE: marketing course creation is not available for those outside edX
	./course-generator/create-courses.sh --studio --ecommerce --marketing course-generator/test-course.json

# Run the course json builder script and use the outputted course json to provision studio, ecommerce, and marketing
# Modify the list of courses in build-course-json.sh beforehand to generate custom courses
build-courses: ## NOTE: marketing course creation is not available for those outside edX
	./course-generator/build-course-json.sh course-generator/tmp-config.json
	./course-generator/create-courses.sh --studio --ecommerce --marketing course-generator/tmp-config.json
	rm course-generator/tmp-config.json

check-memory: ## Check if enough memory has been allocated to Docker
	@if [ `docker info --format '{{json .}}' | python -c "from __future__ import print_function; import sys, json; print(json.load(sys.stdin)['MemTotal'])"` -lt 2095771648 ]; then echo "\033[0;31mWarning, System Memory is set too low!!! Increase Docker memory to be at least 2 Gigs\033[0m"; fi || exit 0

stats: ## Get per-container CPU and memory utilization data
	docker stats --format "table {{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}"
