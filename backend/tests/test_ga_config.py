"""GA4 / GA360 key configuration from the dashboard: validation, server-side storage, masking, access control."""
import json
import os
import stat
import sys

import httpx
import pytest

from app import ga_config

PRIVATE = "-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQCfakefakefake\n-----END PRIVATE KEY-----\n"
KEY = {"type": "service_account", "project_id": "acme-analytics", "private_key_id": "abcdef0123456789wxyz",
       "private_key": PRIVATE, "client_email": "ga-reader@acme-analytics.iam.gserviceaccount.com", "client_id": "1",
       "token_uri": "https://oauth2.googleapis.com/token"}


@pytest.fixture(autouse=True)
async def _clean(client):
    await client.delete("/api/ga/config")
    yield
    await client.delete("/api/ga/config")


async def test_save_masks_and_never_returns_the_key(client):
    r = await client.put("/api/ga/config", json={"property_id": "properties/123456789", "credentials_json": json.dumps(KEY)})
    assert r.status_code == 200, r.text
    v = r.json()
    assert v["configured"] and v["source"] == "dashboard" and v["property_id"] == "123456789"
    assert v["service_account"] == "ga-…@acme-analytics.iam.gserviceaccount.com" and v["key_id_suffix"] == "wxyz"
    for path in ("/api/ga/config", "/api/ga/status", "/api/system/config", "/api/system/metrics"):
        text = (await client.get(path)).text
        assert "PRIVATE KEY" not in text and "abcdef0123456789" not in text and "ga-reader@" not in text, path
    assert (await client.get("/api/ga/status")).json() == {"configured": True}
    key_file = ga_config.secrets_dir() / ga_config.KEY_FILE
    assert json.loads(key_file.read_text())["client_email"] == KEY["client_email"]
    if sys.platform != "win32":
        assert stat.S_IMODE(os.stat(key_file).st_mode) == 0o600


async def test_property_change_keeps_existing_key(client):
    await client.put("/api/ga/config", json={"property_id": "123456789", "credentials_json": json.dumps(KEY)})
    v = (await client.put("/api/ga/config", json={"property_id": "987654321"})).json()
    assert v["property_id"] == "987654321" and v["key_id_suffix"] == "wxyz"


@pytest.mark.parametrize("body,needle", [
    ({"property_id": "G-ABC12345", "credentials_json": json.dumps(KEY)}, "numeric GA4 property ID"),
    ({"property_id": "123456789", "credentials_json": "{not json"}, "not valid JSON"),
    ({"property_id": "123456789", "credentials_json": json.dumps({**KEY, "type": "authorized_user"})}, "service_account"),
    ({"property_id": "123456789", "credentials_json": json.dumps({k: v for k, v in KEY.items() if k != "private_key"})}, "missing: private_key"),
    ({"property_id": "123456789"}, "no key has been saved"),
])
async def test_validation_errors(client, body, needle):
    r = await client.put("/api/ga/config", json=body)
    assert r.status_code == 422 and needle in r.text
    assert (await client.get("/api/ga/config")).json()["configured"] is False


async def test_remove(client):
    await client.put("/api/ga/config", json={"property_id": "123456789", "credentials_json": json.dumps(KEY)})
    assert (await client.delete("/api/ga/config")).json()["configured"] is False
    assert not (ga_config.secrets_dir() / ga_config.KEY_FILE).exists()


async def test_only_local_clients_can_change_keys(client):
    from app.main import app
    remote = httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=("203.0.113.9", 5000)), base_url="http://t")
    async with remote:
        assert (await remote.put("/api/ga/config", json={"property_id": "123456789", "credentials_json": json.dumps(KEY)})).status_code == 403
        assert (await remote.delete("/api/ga/config")).status_code == 403
        assert (await remote.post("/api/ga/test")).status_code == 403
        assert (await remote.get("/api/ga/config")).status_code == 200   # masked status is readable


async def test_connection_reports_errors_without_leaking(client):
    assert (await client.post("/api/ga/test")).json()["ok"] is False                  # not configured
    await client.put("/api/ga/config", json={"property_id": "123456789", "credentials_json": json.dumps(KEY)})
    r = (await client.post("/api/ga/test")).json()                                     # fake key: Google lib rejects it
    assert r["ok"] is False and r["error"] and "PRIVATE KEY" not in r["error"]


def test_error_messages_are_actionable():
    from app.ga_adapter import GA4Adapter
    a = GA4Adapter(ga_config.GAConfig("123456789", KEY, "", "dashboard"))
    PermissionDenied = type("PermissionDenied", (Exception,), {})
    assert "Property access management" in a._explain(PermissionDenied("403")) and KEY["client_email"] in a._explain(PermissionDenied())
    assert "not found" in a._explain(type("NotFound", (Exception,), {})())
