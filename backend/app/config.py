"""Runtime configuration.

Every value can be overridden with an environment variable of the same name
(upper-case) or through ``.env``. Stage timeouts are deliberately separate so a
slow stage can never hold an entire job hostage (US-29).
"""
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # --- GA4 Data API (server-side only, never returned by the API) ---
    ga_property_id: str = ""
    google_application_credentials: str = ""
    ga_credentials_json: str = ""
    ga_measurement_id: str = ""           # expected G-XXXX for audits
    ga_api_secret: str = ""               # Measurement Protocol API secret

    # --- Storage ---
    ga_db_path: str = "./ga_datalayer.db"
    db_busy_timeout_ms: int = 5000
    db_batch_max_pages: int = 25          # pages per write transaction
    db_flush_interval_ms: int = 0         # optional extra wait to grow batches (0 = pure group commit)
    db_queue_max: int = 2000              # write queue bound -> crawler back-pressure
    db_read_pool_size: int = 4

    # --- Concurrency (US-05) ---
    crawl_concurrency: int = 3            # fixed concurrency when adaptive is off / start value
    adaptive_concurrency: bool = True
    min_concurrency: int = 1
    max_concurrency: int = 0              # 0 = auto: max(4, min(24, 4 x CPU count))
    adapt_interval_ms: int = 2000
    adapt_cpu_high: float = 85.0
    adapt_cpu_low: float = 65.0
    adapt_mem_high: float = 85.0
    adapt_failure_rate_high: float = 0.30
    adapt_latency_factor: float = 2.0     # p50 nav latency vs baseline that counts as pressure
    max_browser_rss_mb: int = 3072

    # --- Browser pool (US-04) ---
    browser_count: int = 1
    contexts_per_browser_limit: int = 250  # recycle browser after N contexts
    browser_executable_path: str = ""
    browser_args: str = "--disable-dev-shm-usage,--disable-gpu,--no-first-run,--mute-audio"
    block_service_workers: bool = True
    user_agent: str = ""

    # --- Stage timeouts (US-06 / US-29) ---
    browser_startup_timeout_ms: int = 30000
    context_timeout_ms: int = 10000
    crawl_timeout_ms: int = 30000         # navigation (goto, until DOMContentLoaded)
    dom_ready_timeout_ms: int = 30000     # kept for symmetry; goto waits for DOMContentLoaded
    load_timeout_ms: int = 8000           # wait for window load after DOMContentLoaded
    network_idle_timeout_ms: int = 0      # 0 = never wait for networkidle (trackers keep it busy)
    observe_min_ms: int = 1200            # minimum post-DOMContentLoaded observation window
    observe_quiet_ms: int = 600           # stop when no DL/GA activity for this long
    observe_max_ms: int = 6000            # hard cap for the observation window
    observe_poll_ms: int = 150
    interaction_timeout_ms: int = 1500
    ga_response_timeout_ms: int = 500
    url_deadline_ms: int = 75000          # whole-URL hard deadline (all stages)
    api_timeout_ms: int = 30000

    # Legacy name kept for .env compatibility: maps onto observe_min_ms when set.
    crawl_settle_ms: int | None = None

    # --- Retry (US-27) ---
    crawl_retries: int = 1
    retry_backoff_base_ms: int = 500
    retry_backoff_max_ms: int = 8000

    # --- Resource control (US-07) ---
    block_images: bool = True
    block_fonts: bool = True
    block_media: bool = True
    block_ads: bool = True
    extra_block_patterns: str = ""        # comma separated regex fragments (URL)
    never_block_patterns: str = ""        # comma separated regex fragments (URL)

    # --- Instrumentation / payload limits (US-08/09/30) ---
    max_events_per_page: int = 2000
    max_ga_requests_per_page: int = 1000
    max_interactions_per_page: int = 300
    max_payload_bytes: int = 65536
    max_flatten_leaves: int = 1000
    max_clone_depth: int = 10
    max_string_chars: int = 4000

    # --- Safe interaction probe (US-18) ---
    probe_enabled: bool = True
    max_probes: int = 3
    probe_wait_ms: int = 350              # max wait after each probe click
    probe_settle_ms: int = 150            # ...ends early once DL/GA activity is quiet this long
    post_probe_quiet_ms: int = 300        # quiet window after the last probe
    probe_allow_cart: bool = True
    max_recorded_probe_candidates: int = 30

    # --- Correlation ---
    correlation_window_ms: int = 10000    # GA may arrive up to this long after the DL push
    correlation_early_tolerance_ms: int = 250  # GA "before" DL tolerance (clock/order jitter)
    duplicate_window_ms: int = 2000

    # --- URL normalization (US-03) ---
    url_trailing_slash: str = "strip"     # strip | keep | add
    url_sort_query: bool = False
    url_strip_tracking_params: bool = False
    max_csv_bytes: int = 50 * 1024 * 1024
    max_csv_rows: int = 500000

    # --- Security (US-10 / US-37 / US-38) ---
    redact_sensitive_values: bool = True
    allow_private_targets: bool = False
    secrets_dir: str = "./secrets"        # GA keys saved from the dashboard (git-ignored, owner-only perms)
    allow_remote_config: bool = False     # only loopback clients may save/remove GA keys unless enabled   # only for controlled local development / tests
    allowed_ports: str = ""               # comma separated; empty = any
    ssrf_check_redirects: bool = True
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    # --- Observability ---
    log_level: str = "INFO"
    log_json: bool = True

    max_html_chars: int = Field(default=2500000, description="Deprecated; HTML is no longer retained.")

    def effective_max_concurrency(self) -> int:
        if self.max_concurrency > 0:
            return self.max_concurrency
        import os
        return max(4, min(24, 4 * (os.cpu_count() or 1)))

    def effective_observe_min_ms(self) -> int:
        return self.crawl_settle_ms if self.crawl_settle_ms is not None else self.observe_min_ms


settings = Settings()
