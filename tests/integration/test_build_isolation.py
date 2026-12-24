"""What the console shows about build isolation, and to whom."""

import uuid

import pytest

from app.services import isolation
from tests.integration.conftest import login

pytestmark = pytest.mark.integration


def test_tc_int_166_only_administrators_read_the_reasons(client, admin_tokens, mocker):
    """TC-INT-166: everyone signed in sees whether builds are isolated; the reasons name
    paths on the server, and only an administrator gets those."""
    mocker.patch.object(isolation, "check", return_value=isolation.Status(
        "auto", False, ["A build account can open /srv/packwright/.env"], ["Builds do not read ~/.npmrc"]))
    admin = {"Authorization": f"Bearer {admin_tokens['access_token']}"}
    assert client.get("/api/monitoring/isolation").status_code == 401
    assert client.get("/api/monitoring/isolation", headers=admin).json() == {
        "mode": "auto", "available": False, "problems": ["A build account can open /srv/packwright/.env"],
        "notices": ["Builds do not read ~/.npmrc"],
    }

    name = f"iso-{uuid.uuid4().hex[:8]}"
    r = client.post("/auth/register", json={"username": name, "email": f"{name}@example.com", "password": "Passw0rd!iso"})
    assert r.status_code in (200, 201), r.text
    user_id = next(u["id"] for u in client.get("/api/users", headers=admin).json() if u["username"] == name)
    client.put(f"/api/users/{user_id}/status", json={"is_active": True}, headers=admin)
    user = {"Authorization": f"Bearer {login(client, name, 'Passw0rd!iso')['access_token']}"}
    assert client.get("/api/monitoring/isolation", headers=user).json() == {
        "mode": "auto", "available": False, "problems": [], "notices": []}
