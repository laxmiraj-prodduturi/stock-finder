import pytest


@pytest.fixture(autouse=True)
def _no_live_ai_calls(monkeypatch):
    """api.main loads .env, which may hold a real ANTHROPIC_API_KEY. Tests must
    never call the model; research tests re-enable it with a fake client."""
    monkeypatch.setenv("PICK_RESEARCH_ENABLED", "false")
