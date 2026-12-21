import pytest


@pytest.fixture(autouse=True)
def no_openai_secret_from_the_shell(monkeypatch):
    """A developer's shell must never make a test read a real secret."""

    monkeypatch.delenv("OPENAI_SECRET_ID", raising=False)
