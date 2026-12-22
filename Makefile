COMPOSE := docker compose -f deploy/docker-compose.yaml

.PHONY: up up-lite up-full up-external down build ps logs demo

up:
	$(COMPOSE) --profile default up -d --build

up-lite:
	$(COMPOSE) --profile lite up -d --build

up-full:
	$(COMPOSE) --profile full up -d --build

up-external:
	$(COMPOSE) --profile external up -d --build

down:
	$(COMPOSE) --profile lite --profile default --profile full --profile external down

build:
	$(COMPOSE) --profile full build

ps:
	$(COMPOSE) --profile lite --profile default --profile full --profile external ps

logs:
	$(COMPOSE) logs -f --tail=100

demo:
	python3 deploy/scripts/demo.py
