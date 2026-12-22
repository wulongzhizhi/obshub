COMPOSE := docker compose -f deploy/docker-compose.yaml
COMPOSE_EXT := docker compose -f deploy/docker-compose.yaml -f deploy/docker-compose.external.yaml

.PHONY: up up-lite up-full up-external down build ps logs demo

up:
	$(COMPOSE) up -d --build

up-lite:
	$(COMPOSE) up -d --build --no-deps obshub-config-init obshub-mysql obshub-redis victoriametrics obshub-n9e obshub-bootstrap obshub-log-engine obshub-ssl-monitor obshub-self-categraf obshub-gateway

up-full:
	$(COMPOSE) --profile full up -d --build

up-external:
	$(COMPOSE_EXT) up -d --build

down:
	$(COMPOSE) --profile full down

build:
	$(COMPOSE) --profile full build

ps:
	$(COMPOSE) --profile full ps

logs:
	$(COMPOSE) logs -f --tail=100

demo:
	python3 deploy/scripts/demo.py
