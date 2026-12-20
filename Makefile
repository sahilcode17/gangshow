PY ?= python3
PORT ?= 8000

.PHONY: dev migrate test test-live seed demo generate hash docker-up

dev: migrate
	$(PY) -m uvicorn app.main:app --reload --host 0.0.0.0 --port $(PORT)

migrate:
	$(PY) -m alembic upgrade head

test:
	$(PY) -m pytest -q -m "not live"

test-live:
	$(PY) -m pytest -q -m live

seed: migrate
	$(PY) -m scripts.seed

# make generate GROUP=1 DATE=2026-12-14 [NOTE="make it about the geyser"]
generate:
	@test -n "$(GROUP)" || (echo "usage: make generate GROUP=<id> DATE=<yyyy-mm-dd>"; exit 1)
	@test -n "$(DATE)" || (echo "usage: make generate GROUP=<id> DATE=<yyyy-mm-dd>"; exit 1)
	$(PY) -m scripts.generate --group $(GROUP) --date $(DATE) --note "$(NOTE)"

# seed + generate and approve the whole demo week (builds memory day by day)
demo: seed
	$(PY) -m scripts.generate --group $$($(PY) -c "from app.db import SessionLocal;from app.models import Group;from sqlalchemy import select;from scripts.seed import DEMO_NAME;print(SessionLocal().scalar(select(Group.id).where(Group.name==DEMO_NAME)))") --week --approve

# make hash PASSWORD=secret  -> value for ADMIN_PASSWORD_HASH
hash:
	@$(PY) -c "import bcrypt,sys; print(bcrypt.hashpw(sys.argv[1].encode(), bcrypt.gensalt()).decode())" "$(PASSWORD)"

docker-up:
	docker compose up --build
