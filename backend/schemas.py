from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

ASPECT_DIMENSIONS: dict[str, tuple[int, int]] = {
    "portrait": (832, 1216),
    "square": (1024, 1024),
    "landscape": (1216, 832),
}


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1)


class DesktopNotifyPreferences(BaseModel):
    enabled: bool = True
    jobs: bool = True
    instance: bool = True


class UserPreferences(BaseModel):
    blur_thumbs: bool = False
    desktop_notify: DesktopNotifyPreferences = Field(default_factory=DesktopNotifyPreferences)


class CreateJobRequest(BaseModel):
    job_type: Literal["txt2img", "edit"] = "txt2img"
    model_key: Optional[str] = None
    prompt: str = Field(min_length=1, max_length=2000)
    count: int = Field(default=1, ge=1, le=8)
    aspect: Literal["portrait", "square", "landscape"] = "portrait"
    seed: Optional[int] = Field(default=None, ge=0, le=2147483647)
    source_image_id: Optional[str] = None
    reference_image_ids: list[str] = Field(default_factory=list)


class ModelInfoResponse(BaseModel):
    key: str
    name: str
    family: str
    supports_edit: bool = False
    qwen_variant: Optional[str] = None
    sampler: str
    steps: int
    cfg: float
    clip_skip: int
    prompt_prefix: str
    negative_prompt: str


class GrabberStatusResponse(BaseModel):
    enabled: bool = False
    online: bool = False
    account: Optional[str] = None
    version: Optional[str] = None
    connected_at: Optional[str] = None
    request_id: Optional[str] = None
    state: Optional[str] = None
    gpu: Optional[str] = None
    attempt: Optional[int] = None
    detail: Optional[str] = None


class NotificationEventResponse(BaseModel):
    id: str
    event_key: str
    level: str = "info"
    title: str
    body: str
    created_at: str


class InstanceStatusResponse(BaseModel):
    state: Literal["stopped", "starting", "idle", "busy", "stopping", "error"]
    gpu: str
    session_name: str
    idle_timeout_minutes: int
    idle_remaining_seconds: Optional[int] = None
    balance: Optional[float] = None
    usage_rate: Optional[float] = None
    active_assignments: int = 0
    queued_jobs: int = 0
    current_job_id: Optional[str] = None
    last_error: Optional[str] = None
    attempting_gpu: Optional[str] = None
    waiting_gpu: bool = False
    adopt_web_sessions: bool = True
    upload_max_mb: int = 20
    edit_max_reference_images: int = 3
    edit_model_key: str = "qwen21"
    last_keepalive_at: Optional[str] = None
    last_keepalive_ok: Optional[bool] = None
    last_keepalive_error: Optional[str] = None
    keepalive_fail_streak: int = 0
    grabber: GrabberStatusResponse = Field(default_factory=GrabberStatusResponse)
    latest_notification: Optional[NotificationEventResponse] = None
