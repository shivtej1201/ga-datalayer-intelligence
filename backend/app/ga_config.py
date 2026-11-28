"""GA4 / GA360 Data API configuration store.

Credentials entered in the dashboard are written to ``SECRETS_DIR`` (default
``backend/secrets``, git-ignored) with owner-only permissions. They are read
server-side only; the API exposes nothing but a masked summary
(:func:`public_view`). When nothing was saved from the dashboard, the ``.env``
values (``GA_PROPERTY_ID`` + ``GA_CREDENTIALS_JSON`` / ``GOOGLE_APPLICATION_CREDENTIALS``)
are used, as in v0.5.

GA360 properties use the same GA4 Data API as standard GA4 properties.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import settings

KEY_FILE = "ga_service_account.json"
META_FILE = "ga_config.json"
REQUIRED_KEY_FIELDS = ("type", "project_id", "private_key_id", "private_key", "client_email")


class GAConfigError(ValueError):
    pass


@dataclass
class GAConfig:
    property_id: str = ""
    credentials_info: dict | None = None
    credentials_path: str = ""
    source: str = "none"          # "dashboard" | "env" | "none"
    updated_at: str | None = None

    @property
    def configured(self) -> bool:
        return bool(self.property_id and (self.credentials_info or self.credentials_path))


def secrets_dir() -> Path:
    p = Path(settings.secrets_dir)
    if not p.is_absolute():
        p = Path(__file__).resolve().parents[1] / p
    return p


def normalize_property_id(value: str) -> str:
    v = (value or "").strip()
    v = re.sub(r"^properties/", "", v)
    if not re.fullmatch(r"\d{5,15}", v):
        raise GAConfigError("Property ID must be the numeric GA4 property ID (e.g. 123456789), found in "
                            "GA Admin > Property settings. It is not the G-XXXX Measurement ID.")
    return v


def parse_service_account(raw: str) -> dict:
    if not raw or not raw.strip():
        raise GAConfigError("Service account key is empty.")
    if len(raw) > 20000:
        raise GAConfigError("Service account key is too large to be a Google key file.")
    try:
        info = json.loads(raw)
    except json.JSONDecodeError:
        raise GAConfigError("Service account key is not valid JSON. Upload the .json key file downloaded from "
                            "Google Cloud > IAM > Service accounts > Keys.") from None
    if not isinstance(info, dict):
        raise GAConfigError("Service account key must be a JSON object.")
    missing = [f for f in REQUIRED_KEY_FIELDS if not info.get(f)]
    if missing:
        raise GAConfigError(f"Key file is missing: {', '.join(missing)}. Use a service-account key (not an OAuth client file).")
    if info["type"] != "service_account":
        raise GAConfigError(f"Key type is '{info['type']}', expected 'service_account'.")
    if "PRIVATE KEY" not in info["private_key"]:
        raise GAConfigError("private_key does not look like a PEM private key.")
    return info


def _write_private(path: Path, data: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(data)
        try:
            os.chmod(tmp, 0o600)
        except OSError:  # Windows: NTFS ACLs of the user profile apply
            pass
        os.replace(tmp, path)  # atomic: never a half-written key file
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load() -> GAConfig:
    d = secrets_dir()
    meta_p, key_p = d / META_FILE, d / KEY_FILE
    if meta_p.exists():
        try:
            meta = json.loads(meta_p.read_text(encoding="utf-8"))
            info = json.loads(key_p.read_text(encoding="utf-8")) if key_p.exists() else None
            return GAConfig(meta.get("property_id", ""), info, "", "dashboard", meta.get("updated_at"))
        except (OSError, json.JSONDecodeError):
            pass
    info = None
    if settings.ga_credentials_json:
        try:
            info = json.loads(settings.ga_credentials_json)
        except json.JSONDecodeError:
            info = None
    cfg = GAConfig(settings.ga_property_id or "", info, settings.google_application_credentials or "", "env")
    if not (cfg.property_id or cfg.credentials_info or cfg.credentials_path):
        cfg.source = "none"
    return cfg


def save(property_id: str, credentials_json: str | None) -> GAConfig:
    pid = normalize_property_id(property_id)
    d = secrets_dir()
    if credentials_json and credentials_json.strip():
        info = parse_service_account(credentials_json)
        _write_private(d / KEY_FILE, json.dumps(info))
    elif not (d / KEY_FILE).exists():
        raise GAConfigError("Upload or paste a service-account key (no key has been saved yet).")
    meta = {"property_id": pid, "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    _write_private(d / META_FILE, json.dumps(meta))
    return load()


def clear() -> GAConfig:
    d = secrets_dir()
    for name in (KEY_FILE, META_FILE):
        try:
            (d / name).unlink()
        except FileNotFoundError:
            pass
    return load()


def _mask_email(email: str) -> str:
    local, _, domain = email.partition("@")
    return (local[:3] + "…" if len(local) > 3 else local[:1] + "…") + ("@" + domain if domain else "")


def public_view(cfg: GAConfig) -> dict[str, Any]:
    """The only representation that leaves the server: no private key, no key file contents."""
    info = cfg.credentials_info or {}
    return {
        "configured": cfg.configured,
        "source": cfg.source,
        "property_id": cfg.property_id or None,
        "service_account": _mask_email(info["client_email"]) if info.get("client_email") else
                           ("key file path from .env" if cfg.credentials_path else None),
        "project_id": info.get("project_id"),
        "key_id_suffix": str(info.get("private_key_id", ""))[-4:] or None,
        "updated_at": cfg.updated_at,
        "editable": True,
    }
