from pydantic import BaseModel, HttpUrl, Field

class URLCreate(BaseModel):
    url: HttpUrl
class URLBulkCreate(BaseModel):
    urls: list[HttpUrl] = Field(default_factory=list)
class JobCreate(BaseModel):
    url_ids: list[int] = Field(default_factory=list)
class AuditSettings(BaseModel):
    concurrency: int = Field(default=3, ge=1, le=10)
    settle_ms: int = Field(default=1800, ge=250, le=10000)
