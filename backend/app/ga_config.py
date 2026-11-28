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
MP_FILE = "ga_measurement_protocol.json"   # Measurement Protocol API secret (owner-only, never returned)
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
    measurement_id: str = ""      # expected G-XXXX for audits (not a secret)
    api_secret: str = ""          # Measurement Protocol API secret (secret: never leaves the server)

    @property
    def configured(self) -> bool:
        """Data API access (property + service-account key)."""
        return bool(self.property_id and (self.credentials_info or self.credentials_path))

    @property
    def measurement_protocol_configured(self) -> bool:
        return bool(self.measurement_id and self.api_secret)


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


def normalize_measurement_id(value: str) -> str:
    v = (value or "").strip().upper()
    if not re.fullmatch(r"G-[A-Z0-9]{4,12}", v):
        raise GAConfigError("Measurement ID must look like G-XXXXXXXXXX (GA Admin > Data streams > your web stream).")
    return v


def validate_api_secret(value: str) -> str:
    v = (value or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,100}", v):
        raise GAConfigError("API secret should be the value shown in GA Admin > Data streams > your stream > "
                            "Measurement Protocol API secrets (letters, digits, '-' and '_').")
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


def _read_json(p: Path) -> dict | None:
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
    except (OSError, json.JSONDecodeError):
        return None


def load() -> GAConfig:
    """Dashboard-saved values win field by field; ``.env`` fills whatever was not saved."""
    d = secrets_dir()
    meta = _read_json(d / META_FILE)
    info = _read_json(d / KEY_FILE)
    mp = _read_json(d / MP_FILE) or {}
    env_info = None
    if settings.ga_credentials_json:
        try:
            env_info = json.loads(settings.ga_credentials_json)
        except json.JSONDecodeError:
            env_info = None
    m = meta or {}
    cfg = GAConfig(
        property_id=m.get("property_id") or settings.ga_property_id or "",
        credentials_info=info if info is not None else env_info,
        credentials_path="" if info is not None else (settings.google_application_credentials or ""),
        source="dashboard" if (meta is not None or info is not None or mp) else "env",
        updated_at=m.get("updated_at"),
        measurement_id=m.get("measurement_id") or settings.ga_measurement_id or "",
        api_secret=mp.get("api_secret") or settings.ga_api_secret or "",
    )
    if cfg.source == "env" and not (cfg.property_id or cfg.credentials_info or cfg.credentials_path or cfg.measurement_id
                                    or cfg.api_secret):
        cfg.source = "none"
    return cfg


def save(property_id: str | None = None, credentials_json: str | None = None, measurement_id: str | None = None,
         api_secret: str | None = None, clear_api_secret: bool = False) -> GAConfig:
    """Partial update: ``None`` keeps the saved value. ``measurement_id=""`` clears it."""
    d = secrets_dir()
    meta = _read_json(d / META_FILE) or {}
    changed = False
    has_key = bool(credentials_json and credentials_json.strip())
    if property_id is not None and property_id.strip():
        meta["property_id"] = normalize_property_id(property_id)
        if not has_key and not (d / KEY_FILE).exists():
            raise GAConfigError("Upload or paste a service-account key (no key has been saved yet).")
        changed = True
    elif has_key and not meta.get("property_id"):
        raise GAConfigError("Enter the GA4 Property ID this service-account key should read.")
    if measurement_id is not None:
        meta["measurement_id"] = normalize_measurement_id(measurement_id) if measurement_id.strip() else ""
        changed = True
    secret = validate_api_secret(api_secret) if api_secret and api_secret.strip() else None
    if not (changed or has_key or secret or clear_api_secret):
        raise GAConfigError("Nothing to save.")
    # validate everything before writing anything
    info = parse_service_account(credentials_json) if has_key else None
    if info is not None:
        _write_private(d / KEY_FILE, json.dumps(info))
    if secret:
        _write_private(d / MP_FILE, json.dumps({"api_secret": secret}))
    elif clear_api_secret:
        try:
            (d / MP_FILE).unlink()
        except FileNotFoundError:
            pass
    meta["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    _write_private(d / META_FILE, json.dumps(meta))
    return load()


def clear() -> GAConfig:
    d = secrets_dir()
    for name in (KEY_FILE, META_FILE, MP_FILE):
        try:
            (d / name).unlink()
        except FileNotFoundError:
            pass
    return load()


_EXPECTED_CACHE: tuple[float, str] | None = None


def expected_measurement_id() -> str:
    """Expected G-ID for audits, cached on the config file's mtime (read once per job, not per page)."""
    global _EXPECTED_CACHE
    p = secrets_dir() / META_FILE
    try:
        mtime = p.stat().st_mtime
    except OSError:
        mtime = -1.0
    if _EXPECTED_CACHE is None or _EXPECTED_CACHE[0] != mtime:
        _EXPECTED_CACHE = (mtime, load().measurement_id)
    return _EXPECTED_CACHE[1]


def _mask_email(email: str) -> str:
    local, _, domain = email.partition("@")
    return (local[:3] + "…" if len(local) > 3 else local[:1] + "…") + ("@" + domain if domain else "")


def public_view(cfg: GAConfig) -> dict[str, Any]:
    """The only representation that leaves the server: no private key, no key file, no API secret."""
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
        "measurement_id": cfg.measurement_id or None,
        "api_secret_set": bool(cfg.api_secret),
        "api_secret_suffix": cfg.api_secret[-4:] if len(cfg.api_secret) >= 12 else None,
        "measurement_protocol_configured": cfg.measurement_protocol_configured,
        "editable": True,
    }
