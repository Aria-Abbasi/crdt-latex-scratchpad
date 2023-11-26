"""Shared fixtures: a temporary SQLite database and a live ASGI test client."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from helpers import build_settings

from server.config import Settings
from server.main import create_app


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return build_settings(tmp_path)


@pytest.fixture
def client(settings: Settings) -> TestClient:
    app = create_app(settings)
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def room(client: TestClient) -> str:
    response = client.post("/api/rooms", json={"title": "Test Room"})
    assert response.status_code == 201, response.text
    return response.json()["id"]
