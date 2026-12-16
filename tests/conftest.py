import pytest


@pytest.fixture(autouse=True)
def _private_config_dir(tmp_path, monkeypatch):
    """Keep config.json and reply_timing.log out of the real per-user config folder."""
    monkeypatch.setenv("CS2BOT_CONFIG", str(tmp_path / "config.json"))
