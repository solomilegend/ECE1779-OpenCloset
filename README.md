# ECE1779-OpenCloset

## Local development

Requires Python 3.13+ and a PostgreSQL 18 server. The commands below assume Git Bash.

```bash
python -m venv .venv
.venv/Scripts/pip install -r requirements-dev.txt   # .venv/bin/ on macOS/Linux

export DATABASE_URL=postgresql://opencloset:dev@localhost:55432/opencloset
export SECRET_KEY=dev-secret-key-0123456789abcdef0123456789

.venv/Scripts/alembic upgrade head          # create or upgrade the schema
.venv/Scripts/uvicorn app.main:app --reload # http://localhost:8000
```

If you have no local Postgres, one throwaway option is
`docker run -d --name oc-devdb -e POSTGRES_USER=opencloset -e POSTGRES_PASSWORD=dev -e POSTGRES_DB=opencloset -p 55432:5432 postgres:18`.

Tests run against a real Postgres database (`opencloset_test`, created automatically on the same server;
override with `TEST_DATABASE_URL`):

```bash
.venv/Scripts/python -m pytest
```

Schema changes: edit `app/models.py`, then `alembic revision --autogenerate -m "..."`, review the
generated file in `migrations/versions/`, and run `alembic check` to confirm the models and migrations agree.
