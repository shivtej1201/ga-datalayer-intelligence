from pydantic_settings import BaseSettings, SettingsConfigDict
class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    ga_property_id: str = ""
    google_application_credentials: str = ""
    ga_credentials_json: str = ""
    crawl_timeout_ms: int = 30000
    crawl_settle_ms: int = 1800
    crawl_retries: int = 1
    crawl_concurrency: int = 3
    max_html_chars: int = 2500000
    redact_sensitive_values: bool = True
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
settings=Settings()
