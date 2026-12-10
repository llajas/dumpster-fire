import json
import urllib.request
from types import SimpleNamespace

from controller.config import Settings
from controller.flame import FlameSnapshot
from controller.status import Status, serve


def test_observer_opt_in_and_http_snapshot():
    settings = Settings(host="example.invalid", api_key="unused")
    assert settings.flame_observer_enabled is False
    flame = FlameSnapshot()
    with serve(SimpleNamespace(status=Status()), flame):
        with urllib.request.urlopen("http://127.0.0.1:8080/flame", timeout=2) as response:
            assert response.headers["Content-Type"] == "application/json"
            assert json.load(response) == {"state": "unknown", "event_id": None, "event_at": None}
        flame.observe(False)
        flame.observe(True)
        with urllib.request.urlopen("http://127.0.0.1:8080/flame", timeout=2) as response:
            data = json.load(response)
            assert data == flame.snapshot()
            assert data["event_id"] and data["event_at"]
