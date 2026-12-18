COMPOSE := docker compose -f deploy/docker-compose.yaml

.PHONY: up down ps logs

up:
	$(COMPOSE) up -d --build

down:
	$(COMPOSE) down

ps:
	$(COMPOSE) ps

logs:
	$(COMPOSE) logs -f --tail=100
