import json, os
from typing import Any
from .config import settings

class GA4Adapter:
    """Read-only GA4 Data API boundary. Credentials stay server-side."""

    def configured(self) -> bool:
        return bool(settings.ga_property_id and (
            settings.google_application_credentials or settings.ga_credentials_json
        ))

    def _client(self):
        from google.analytics.data_v1beta import BetaAnalyticsDataClient
        if settings.ga_credentials_json:
            info = json.loads(settings.ga_credentials_json)
            from google.oauth2 import service_account
            creds = service_account.Credentials.from_service_account_info(
                info, scopes=["https://www.googleapis.com/auth/analytics.readonly"]
            )
            return BetaAnalyticsDataClient(credentials=creds)
        if settings.google_application_credentials:
            os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = settings.google_application_credentials
        return BetaAnalyticsDataClient()

    def fetch_event_inventory(self) -> list[dict[str, Any]]:
        if not self.configured():
            return []
        from google.analytics.data_v1beta import types
        client = self._client()
        request = types.RunReportRequest(
            property=f"properties/{settings.ga_property_id}",
            dimensions=[types.Dimension(name="eventName")],
            metrics=[types.Metric(name="eventCount")],
            date_ranges=[types.DateRange(start_date="30daysAgo", end_date="today")],
            limit=100000,
        )
        response = client.run_report(request)
        result = []
        for row in response.rows:
            result.append({
                "event_name": row.dimension_values[0].value,
                "event_count": float(row.metric_values[0].value or 0),
                "parameter_json": "{}",
            })
        return result
