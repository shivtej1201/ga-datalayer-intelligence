"""Read-only GA4 / GA360 Data API boundary. Credentials stay server-side."""
from __future__ import annotations

from typing import Any

from . import ga_config

SCOPES = ["https://www.googleapis.com/auth/analytics.readonly"]


class GA4Adapter:
    def __init__(self, cfg: ga_config.GAConfig | None = None):
        self.cfg = cfg or ga_config.load()

    def configured(self) -> bool:
        return self.cfg.configured

    def _client(self):
        from google.analytics.data_v1beta import BetaAnalyticsDataClient
        from google.oauth2 import service_account
        if self.cfg.credentials_info:
            creds = service_account.Credentials.from_service_account_info(self.cfg.credentials_info, scopes=SCOPES)
        else:
            # Explicit file credentials (no process-wide GOOGLE_APPLICATION_CREDENTIALS mutation).
            creds = service_account.Credentials.from_service_account_file(self.cfg.credentials_path, scopes=SCOPES)
        return BetaAnalyticsDataClient(credentials=creds)

    def fetch_event_inventory(self) -> list[dict[str, Any]]:
        if not self.configured():
            return []
        from google.analytics.data_v1beta import types
        client = self._client()
        request = types.RunReportRequest(
            property=f"properties/{self.cfg.property_id}",
            dimensions=[types.Dimension(name="eventName")],
            metrics=[types.Metric(name="eventCount")],
            date_ranges=[types.DateRange(start_date="30daysAgo", end_date="today")],
            limit=100000,
        )
        response = client.run_report(request, timeout=60)
        return [{"event_name": row.dimension_values[0].value, "event_count": float(row.metric_values[0].value or 0),
                 "parameter_json": "{}"} for row in response.rows]

    def test_connection(self) -> dict[str, Any]:
        """Verify the key can read the property: metadata (dimensions/metrics incl. GA360 custom
        definitions) + a 1-row report. Errors are translated into actionable messages."""
        if not self.configured():
            return {"ok": False, "error": "GA4 is not configured: add a Property ID and a service-account key."}
        try:
            from google.analytics.data_v1beta import types
            client = self._client()
            meta = client.get_metadata(name=f"properties/{self.cfg.property_id}/metadata", timeout=20)
            rep = client.run_report(types.RunReportRequest(
                property=f"properties/{self.cfg.property_id}", metrics=[types.Metric(name="eventCount")],
                date_ranges=[types.DateRange(start_date="7daysAgo", end_date="today")], limit=1), timeout=20)
            events_7d = int(rep.rows[0].metric_values[0].value) if rep.rows else 0
            custom = [d.api_name for d in meta.dimensions if d.api_name.startswith("customEvent:")]
            return {"ok": True, "property_id": self.cfg.property_id, "dimensions": len(meta.dimensions),
                    "metrics": len(meta.metrics), "custom_event_dimensions": len(custom), "events_last_7_days": events_7d}
        except ImportError:
            return {"ok": False, "error": "google-analytics-data is not installed on the server (pip install -r requirements.txt)."}
        except Exception as exc:  # noqa: BLE001 - mapped to a user-facing message below
            return {"ok": False, "error": self._explain(exc)}

    def _explain(self, exc: Exception) -> str:
        name = type(exc).__name__
        email = (self.cfg.credentials_info or {}).get("client_email", "the service account")
        if name in ("PermissionDenied", "Forbidden"):
            return (f"Access denied. In GA Admin > Property access management, add {email} as Viewer for property "
                    f"{self.cfg.property_id}, and make sure the Google Analytics Data API is enabled in its Cloud project.")
        if name == "NotFound":
            return f"Property {self.cfg.property_id} was not found. Check the numeric Property ID (GA Admin > Property settings)."
        if name in ("Unauthenticated", "RefreshError"):
            return "Google rejected the key (revoked, deleted or wrong key file). Create a new key for the service account."
        if name == "InvalidArgument":
            return f"Google rejected the request: {str(exc)[:200]}"
        if name in ("ServiceUnavailable", "DeadlineExceeded", "RetryError", "TransportError"):
            return "Could not reach the Google Analytics Data API (network/proxy). Try again or check outbound access."
        return f"{name}: {str(exc)[:200]}"
