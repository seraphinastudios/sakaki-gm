import pytest


@pytest.fixture(autouse=True)
def no_picture_key(monkeypatch, tmp_path):
    """A table that starts in a test must not draw with the key of this machine."""
    monkeypatch.setenv("SAKAKI_PICTURES_KEY_FILE", str(tmp_path / "no.key"))
    monkeypatch.setenv("SAKAKI_PICTURES_URL", "http://127.0.0.1:9/none")
