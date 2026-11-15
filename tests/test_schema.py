"""The ORM models (app/models.py) must match the Alembic migrations exactly."""

import os

from alembic import command
from alembic.config import Config

from tests.conftest import ROOT


def test_models_match_migrations(migrated_db):
    # Raises if `alembic revision --autogenerate` would generate any operation.
    command.check(Config(os.path.join(ROOT, "alembic.ini")))
