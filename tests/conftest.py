import pytest


@pytest.fixture(autouse=True)
def _no_live_ai_calls(monkeypatch):
    """api.main loads .env, which may hold a real ANTHROPIC_API_KEY. Tests must
    never call the model; research tests re-enable it with a fake client."""
    monkeypatch.setenv("PICK_RESEARCH_ENABLED", "false")


@pytest.fixture(autouse=True)
def _isolated_db(tmp_path, monkeypatch):
    """Each test gets its own empty SQLite file, never the developer's stockfinder.db
    (the AutoPilot loops now write analytics rows on every scan)."""
    from sqlalchemy import create_engine

    from api import database

    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}", connect_args={"check_same_thread": False})
    database.Base.metadata.create_all(engine)
    monkeypatch.setattr(database, "engine", engine)
    yield engine
    engine.dispose()
