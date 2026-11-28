from pydantic import BaseModel, Field


class URLCreate(BaseModel):
    url: str = Field(min_length=1, max_length=4096)


class URLBulkCreate(BaseModel):
    # Plain strings: each URL is validated individually so one bad row never rejects the batch.
    urls: list[str] = Field(default_factory=list, max_length=100000)


class JobCreate(BaseModel):
    url_ids: list[int] = Field(default_factory=list)
    project_id: int = 1


class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    allowed_domains: list[str] = Field(default_factory=list)


class ProjectUpdate(BaseModel):
    allowed_domains: list[str] | None = None
    name: str | None = None


class AuditSettings(BaseModel):
    concurrency: int = Field(default=3, ge=1, le=10)
    settle_ms: int = Field(default=1800, ge=250, le=10000)
