import pytest

import app as bacheca


@pytest.fixture
def client(tmp_path):
    bacheca.app.config.update(DATABASE=str(tmp_path / "t.db"), TESTING=True)
    return bacheca.app.test_client()


def test_a_note_is_published_and_listed(client):
    assert "Ancora nessuna nota" in client.get("/").get_data(as_text=True)
    client.post("/notes", data={"author": "Ada", "text": "Riunione alle 10"})
    page = client.get("/").get_data(as_text=True)
    assert "Ada" in page and "Riunione alle 10" in page


def test_an_empty_note_is_ignored(client):
    client.post("/notes", data={"author": "Ada", "text": "  "})
    assert "Ancora nessuna nota" in client.get("/").get_data(as_text=True)


def test_health(client):
    assert client.get("/health").get_json() == {"ok": True}
