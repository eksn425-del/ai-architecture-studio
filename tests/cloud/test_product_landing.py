"""Public product preview and existing service pages have separate dependencies."""
from html.parser import HTMLParser
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from cloud.config import Settings
from cloud.main import create_app

SITE = Path(__file__).resolve().parents[2] / "website"


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = set()
        self.targets = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if "id" in attrs:
            assert attrs["id"] not in self.ids
            self.ids.add(attrs["id"])
        for key in ("src", "href"):
            if key in attrs:
                self.targets.append(attrs[key])


@pytest.fixture
def client(tmp_path):
    app = create_app(Settings(
        database_url="sqlite:///" + str(tmp_path / "landing.sqlite"),
        session_secret="local-test-secret-do-not-use-in-production",
        environment="test",
        website_dir=str(SITE),
    ))
    try:
        with TestClient(app) as browser:
            yield browser
    finally:
        app.state.engine.dispose()


def test_landing_is_portable_and_requires_no_credentials(client):
    page = client.get("/")
    assert page.status_code == 200
    assert page.content == (SITE / "index.html").read_bytes()
    assert '<h1' in page.text and 'id="cases"' in page.text
    assert 'assets/landing.js' in page.text and 'assets/site.js' not in page.text
    links = Links()
    links.feed(page.text)
    for target in set(links.targets):
        if target.startswith("#"):
            assert target[1:] in links.ids
        else:
            assert target.startswith("assets/")
            response = client.get("/" + target)
            assert response.status_code == 200
            assert response.content == (SITE / target).read_bytes()
            assert "text/html" not in response.headers["content-type"]


def test_service_routes_still_use_control_plane(client):
    for route in ("/auth/login", "/pricing", "/docs/start", "/download", "/account/device", "/privacy"):
        page = client.get(route)
        assert page.content == (SITE / "services.html").read_bytes()
        assert 'src="/assets/site.js"' in page.text
    assert client.get("/api/nonexistent").status_code == 404
    assert client.get("/assets/missing.webp").status_code == 404
