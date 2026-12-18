from __future__ import annotations

import errno
import fcntl
import os
import re
import secrets
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Dict, Iterator, List, Literal, Optional

import bcrypt
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from ruamel.yaml import YAML

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def get_studio_home() -> Path:
    """返回私有配置与运行态数据根目录（COLAB_STUDIO_HOME），默认回退到代码仓库根。"""
    raw = os.environ.get("COLAB_STUDIO_HOME", "").strip()
    if raw:
        return Path(raw).expanduser().resolve()
    return PROJECT_ROOT

USERNAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,31}$")
BCRYPT_HASH_RE = re.compile(r"^\$(2a|2b|2y)\$(0[4-9]|[12][0-9]|3[01])\$[./A-Za-z0-9]{53}$")
BCRYPT_MAX_BYTES = 72
BCRYPT_COST = 12


def is_valid_bcrypt_hash(value: str) -> bool:
    return isinstance(value, str) and bool(BCRYPT_HASH_RE.fullmatch(value))


def hash_plaintext_password(plain: str) -> str:
    raw = plain.encode("utf-8")
    if len(raw) > BCRYPT_MAX_BYTES:
        raise ValueError("用户明文密码 UTF-8 长度超过 bcrypt 72 字节上限")
    return bcrypt.hashpw(raw, bcrypt.gensalt(rounds=BCRYPT_COST)).decode("ascii")


def _validate_password_value(value: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("用户密码不能为空")
    if value.startswith("$2"):
        if not is_valid_bcrypt_hash(value):
            raise ValueError("用户密码 hash 格式非法（仅允许完整的 $2a$/$2b$/$2y$ bcrypt hash）")
        return value
    if len(value.encode("utf-8")) > BCRYPT_MAX_BYTES:
        raise ValueError("用户明文密码 UTF-8 长度超过 bcrypt 72 字节上限")
    return value


class UserConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str
    password: str
    role: Literal["admin", "user"] = "user"

    @field_validator("username")
    @classmethod
    def _validate_username(cls, v: str) -> str:
        s = (v or "").strip()
        if not s or not USERNAME_RE.fullmatch(s):
            raise ValueError("用户名必须为 1–32 位字母或数字开头，仅允许字母、数字、点、下划线、连字符")
        return s

    @field_validator("password")
    @classmethod
    def _validate_password(cls, v: str) -> str:
        return _validate_password_value(v)


class ServerConfig(BaseModel):
    host: str = "0.0.0.0"
    port: int = 3018
    data_dir: str = "./data"
    session_secret: str = "dev-secret-change-me"
    upload_max_mb: int = 20


class AuthConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    users: List[UserConfig]
    cookie_max_age_days: int = 30

    @model_validator(mode="after")
    def _validate_users(self) -> "AuthConfig":
        if not self.users:
            raise ValueError("auth.users 至少需要配置 1 个用户")
        seen: set[str] = set()
        for u in self.users:
            if u.username in seen:
                raise ValueError(f"auth.users 中存在重复用户名: {u.username}")
            seen.add(u.username)
        return self

    def get_user(self, username: str) -> Optional[UserConfig]:
        for u in self.users:
            if u.username == username:
                return u
        return None


class ProxyConfig(BaseModel):
    http: str = ""
    https: str = ""
    all: str = ""
    no_proxy: str = "localhost,127.0.0.1"


class CivitaiConfig(BaseModel):
    api_key: str = ""


class HuggingFaceConfig(BaseModel):
    token: str = ""


class GrabberConfig(BaseModel):
    enabled: bool = False
    token: str = ""
    notebook_url: str = ""
    targets: List[str] = Field(default_factory=lambda: ["H100", "A100"])
    accept: List[str] = Field(default_factory=lambda: ["H100", "A100", "G4"])
    select_order: List[str] = Field(default_factory=lambda: ["H100", "G4"])
    interval_s: int = Field(default=60, ge=10, le=3600)
    max_minutes: int = Field(default=60, ge=1, le=720)
    auto_reconnect_on_inactivity: bool = False


class NotifyConfig(BaseModel):
    enabled: bool = False
    wecom_webhook: str = ""
    public_url: str = ""
    grabber_offline_alert_minutes: int = Field(default=10, ge=1, le=120)
    error_dedupe_minutes: int = Field(default=10, ge=1, le=120)
    # 只有这些事件类别（event_key 冒号前缀）推送企业微信；其余只走前端浏览器通知
    wecom_events: list[str] = Field(default_factory=lambda: ["grabber", "grabber_offline_waiting"])


class ColabConfig(BaseModel):
    session_name: str = "colab-studio"
    gpu: str = "L4"
    gpu_preference: List[str] = Field(default_factory=list)
    adopt_web_sessions: bool = True
    idle_timeout_minutes: int = 30
    idle_timeout_minutes_big: int = 240
    idle_keepalive_interval_seconds: int = 480
    drive_folder: str = "colab-studio-models"
    drive_quota_project: str = ""
    drive_download_workers: int = 8
    edit_model_key: str = "qwen21"
    edit_max_long_side: int = 1280
    edit_max_reference_images: int = 3
    batch_max_jobs: int = Field(default=8, ge=1, le=32)
    qwen_no_offload_min_vram_gb: float = 36.0
    dual_resident_min_vram_gb: float = 60.0
    start_max_retries: int = 3
    start_retry_max_seconds: int = 600
    start_retry_base_delay_seconds: float = 15.0
    pip_packages: List[str] = Field(
        default_factory=lambda: [
            "diffusers>=0.43.0",
            "transformers",
            "accelerate",
            "safetensors",
            "peft",
            "torchao>=0.16.0",
            "requests",
            "hf_transfer",
            "sentencepiece",
        ]
    )

    @property
    def effective_gpu_preference(self) -> List[str]:
        prefs = [g.strip() for g in self.gpu_preference if g and g.strip()]
        return prefs or [self.gpu]


class ModelPreset(BaseModel):
    name: str
    family: str = "sdxl"
    civitai_version_id: Optional[int] = None
    hf_repo: Optional[str] = None
    hf_filename: Optional[str] = None
    filename: str = ""
    qwen_variant: Optional[str] = None
    base_hf_repo: Optional[str] = None
    transformer_hf_repo: Optional[str] = None
    transformer_subfolder: Optional[str] = None
    lora_hf_repo: Optional[str] = None
    lora_weight_name: Optional[str] = None
    supports_edit: bool = False
    max_long_side: Optional[int] = None
    sampler: str = "dpmpp_2m_sde_karras"
    steps: int = 30
    cfg: float = 5.0
    clip_skip: int = 1
    prompt_prefix: str = ""
    negative_prompt: str = ""

    @field_validator("qwen_variant")
    @classmethod
    def _forbid_bnb_nf4(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        norm = v.strip().lower()
        if "nf4" in norm:
            raise ValueError("禁止使用 bnb NF4 量化（实测会产生严重斑驳噪点），请改用 chatrlabs_fp8 或 official_bf16")
        if norm and norm not in ("chatrlabs_fp8", "official_bf16"):
            raise ValueError(f"不支持的 qwen_variant: {v}（可选 chatrlabs_fp8 / official_bf16）")
        return norm or None


class AppConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    server: ServerConfig = Field(default_factory=ServerConfig)
    auth: AuthConfig
    proxy: ProxyConfig = Field(default_factory=ProxyConfig)
    civitai: CivitaiConfig = Field(default_factory=CivitaiConfig)
    huggingface: HuggingFaceConfig = Field(default_factory=HuggingFaceConfig)
    grabber: GrabberConfig = Field(default_factory=GrabberConfig)
    notify: NotifyConfig = Field(default_factory=NotifyConfig)
    colab: ColabConfig = Field(default_factory=ColabConfig)
    models: Dict[str, ModelPreset] = Field(default_factory=dict)

    @property
    def home_path(self) -> Path:
        return get_studio_home()

    @property
    def data_path(self) -> Path:
        p = Path(self.server.data_dir)
        return p if p.is_absolute() else (self.home_path / p).resolve()

    @property
    def images_path(self) -> Path:
        return self.data_path / "images"

    @property
    def thumbs_path(self) -> Path:
        return self.data_path / "thumbs"

    @property
    def session_events_path(self) -> Path:
        return self.data_path / "session_events"

    @property
    def db_path(self) -> Path:
        primary = self.data_path / "colab_studio.db"
        legacy = self.data_path / "imgen.db"
        if not primary.exists() and legacy.exists():
            return legacy
        return primary

    @property
    def endpoints_path(self) -> Path:
        return self.data_path / "colab_endpoints.json"

    @property
    def adopted_endpoints_path(self) -> Path:
        return self.data_path / "colab_adopted_endpoints.json"

    @property
    def active_session_path(self) -> Path:
        return self.data_path / "active_session.json"

    @property
    def resolved_hf_token(self) -> str:
        if self.huggingface.token:
            return self.huggingface.token.strip()
        env_tok = os.environ.get("HF_TOKEN", "").strip()
        if env_tok:
            return env_tok
        env_file = self.home_path / ".env"
        if env_file.exists():
            try:
                for line in env_file.read_text(encoding="utf-8").splitlines():
                    s = line.strip()
                    if s.startswith("HF_TOKEN="):
                        return s.split("=", 1)[1].strip().strip('"').strip("'")
            except OSError:
                pass
        return ""


def _make_yaml() -> YAML:
    y = YAML(typ="rt")
    y.preserve_quotes = True
    y.width = 4096
    return y


@contextmanager
def _config_file_lock(cfg_path: Path, timeout_s: float = 10.0) -> Iterator[None]:
    lock_path = cfg_path.parent / f".{cfg_path.name}.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    deadline = time.monotonic() + timeout_s
    acquired = False
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"等待配置文件锁超时: {cfg_path}")
                time.sleep(0.05)
        yield
    finally:
        if acquired:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        os.close(fd)


def _atomic_write_yaml(cfg_path: Path, y: YAML, doc: object) -> None:
    tmp_path = cfg_path.parent / f".{cfg_path.name}.{secrets.token_hex(8)}.tmp"
    fd = os.open(str(tmp_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            y.dump(doc, f)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.replace(str(tmp_path), str(cfg_path))
        except OSError as exc:
            # Docker 单文件 bind mount 目标不可 replace（EBUSY/EXDEV），在锁内安全降级为就地覆写
            if exc.errno not in (errno.EBUSY, errno.EXDEV):
                raise
            content = tmp_path.read_text(encoding="utf-8")
            with open(cfg_path, "w", encoding="utf-8") as target:
                target.write(content)
                target.flush()
                os.fsync(target.fileno())
            tmp_path.unlink(missing_ok=True)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _needs_config_rewrite(doc: object) -> bool:
    if not isinstance(doc, dict):
        return False
    auth = doc.get("auth")
    if not isinstance(auth, dict):
        return False
    if "password_hash" in auth and "users" not in auth:
        return True
    users = auth.get("users")
    if isinstance(users, list):
        for item in users:
            if isinstance(item, dict):
                pw = item.get("password")
                if isinstance(pw, str) and pw and not pw.startswith("$2"):
                    return True
    return False


def _validate_and_prepare_doc(doc: object) -> tuple[AppConfig, bool]:
    """校验整份配置；若存在旧 password_hash 或明文密码，在通过完整 Schema 校验后再生成 hash 并就地修改 AST。"""
    if not isinstance(doc, dict):
        raise ValueError("配置文件根节点必须为 YAML 映射")
    auth = doc.get("auth")
    if not isinstance(auth, dict):
        raise ValueError("缺少 auth 配置段")

    migrated_legacy = False
    if "password_hash" in auth and "users" not in auth:
        legacy_hash = auth.get("password_hash")
        if not isinstance(legacy_hash, str) or not is_valid_bcrypt_hash(legacy_hash):
            raise ValueError("旧配置 auth.password_hash 不是合法完整的 bcrypt hash，拒绝自动迁移")
        # 先构造候选用作完整 Schema 校验，不提前污染原 doc
        candidate = dict(doc)
        candidate_auth = dict(auth)
        candidate_auth.pop("password_hash", None)
        candidate_auth["users"] = [{"username": "admin", "password": legacy_hash, "role": "admin"}]
        candidate["auth"] = candidate_auth
        cfg = AppConfig.model_validate(candidate)
        # 完整校验通过后再就地改 AST
        auth.pop("password_hash", None)
        auth["users"] = [{"username": "admin", "password": legacy_hash, "role": "admin"}]
        migrated_legacy = True
    else:
        cfg = AppConfig.model_validate(doc)

    # 检查是否存在需要升级为 bcrypt hash 的明文密码
    upgraded_plaintext = False
    users_node = auth.get("users")
    if isinstance(users_node, list):
        for idx, user_cfg in enumerate(cfg.auth.users):
            if not is_valid_bcrypt_hash(user_cfg.password):
                hashed = hash_plaintext_password(user_cfg.password)
                users_node[idx]["password"] = hashed
                user_cfg.password = hashed
                upgraded_plaintext = True

    return cfg, (migrated_legacy or upgraded_plaintext)


def load_config(path: str | Path | None = None) -> AppConfig:
    cfg_path = Path(
        path
        or os.environ.get("COLAB_STUDIO_CONFIG")
        or os.environ.get("IMGEN_CONFIG")
        or (get_studio_home() / "config.yaml")
    )
    if not cfg_path.exists():
        raise FileNotFoundError(f"配置文件不存在: {cfg_path}")

    y = _make_yaml()
    doc = y.load(cfg_path.read_text(encoding="utf-8")) or {}

    if _needs_config_rewrite(doc):
        # 需迁移旧配置或升级明文密码：加跨进程文件锁并在锁内重读最新文件后原子写回
        with _config_file_lock(cfg_path):
            y_locked = _make_yaml()
            latest_doc = y_locked.load(cfg_path.read_text(encoding="utf-8")) or {}
            cfg, dirty = _validate_and_prepare_doc(latest_doc)
            if dirty:
                _atomic_write_yaml(cfg_path, y_locked, latest_doc)
    else:
        cfg, _ = _validate_and_prepare_doc(doc)

    cfg.data_path.mkdir(parents=True, exist_ok=True)
    cfg.images_path.mkdir(parents=True, exist_ok=True)
    cfg.thumbs_path.mkdir(parents=True, exist_ok=True)
    cfg.session_events_path.mkdir(parents=True, exist_ok=True)
    return cfg
