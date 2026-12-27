"""Process configuration loaded from the environment."""

from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.shared.origin import parse_allowed_origins

_BACKEND_ROOT = Path(__file__).resolve().parents[2]
_REPO_ROOT = _BACKEND_ROOT.parent


def _env_files() -> tuple[str, ...]:
    candidates = (_REPO_ROOT / ".env", _BACKEND_ROOT / ".env")
    return tuple(str(path) for path in candidates if path.is_file())


class Settings(BaseSettings):
    """Runtime settings.

    Session lifetimes stay unset until the project confirms T-1.
    SameSite=Lax and the CSRF/Origin checks are fixed by the design and have
    no switch here.
    """

    model_config = SettingsConfigDict(
        env_file=_env_files() or None,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = "local"
    database_url: str
    database_url_migrator: str | None = None
    storage_dir: str = "./data/uploads"
    # Built frontend directory (dist or standalone web dir). Relative paths
    # resolve from the repository/package root, like storage_dir. Production
    # mode requires index.html and a non-empty assets/ directory here.
    frontend_dist_dir: str = "frontend/dist"
    max_upload_mb: int = Field(default=20, ge=1)
    allow_register: bool = True
    cookie_secure: bool = False
    session_absolute_ttl_seconds: int | None = None
    session_idle_ttl_seconds: int | None = None
    session_touch_interval_seconds: int = Field(default=60, ge=1)
    parse_max_concurrency: int = Field(default=2, ge=1, le=32)
    parse_queue_timeout_seconds: float = Field(default=5.0, gt=0)
    allowed_origins: str = ""
    llm_enabled: bool = False
    llm_provider: str = "deepseek"
    llm_api_key: str = ""
    llm_base_url: str = "https://api.deepseek.com"
    llm_model: str = ""
    # Hard per-Job provider-call budget. One is the safe default: a Job may
    # make one real request and must not use a schema repair unless the owner
    # explicitly raises this to 2 or more.
    llm_max_calls_per_job: int = Field(default=1, ge=1, le=20)
    # P3.2-A personal AI configuration paths. The API only receives the
    # non-secret config directory; the Worker receives both paths explicitly
    # and decrypts the DPAPI secret file itself. Neither is read from the
    # repository root .env by the production/personal entries.
    ai_config_dir: str = ""
    ai_secrets_dir: str = ""

    @field_validator("allowed_origins")
    @classmethod
    def _allowed_origins_must_be_valid(cls, value: str) -> str:
        return ",".join(parse_allowed_origins(value))

    @field_validator("session_absolute_ttl_seconds", "session_idle_ttl_seconds")
    @classmethod
    def _session_ttl_must_be_positive(cls, value: int | None) -> int | None:
        if value is not None and value <= 0:
            raise ValueError("session ttl must be a positive number of seconds")
        return value

    @model_validator(mode="after")
    def _touch_window_must_fit_idle_ttl(self) -> "Settings":
        if (
            self.session_idle_ttl_seconds is not None
            and self.session_touch_interval_seconds * 5 > self.session_idle_ttl_seconds
        ):
            raise ValueError(
                "session_touch_interval_seconds must be at most one fifth of "
                "session_idle_ttl_seconds"
            )
        return self

    @property
    def storage_path(self) -> Path:
        path = Path(self.storage_dir)
        if not path.is_absolute():
            path = _REPO_ROOT / path
        return path

    @property
    def frontend_dist_path(self) -> Path:
        path = Path(self.frontend_dist_dir)
        if not path.is_absolute():
            path = _REPO_ROOT / path
        return path.resolve()

    @property
    def is_production(self) -> bool:
        return self.app_env.strip().lower() == "production"

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @property
    def allowed_origin_list(self) -> tuple[str, ...]:
        return tuple(part for part in self.allowed_origins.split(",") if part)


class _ExplicitFileSettings(Settings):
    """Settings loaded from an explicit env file, ignoring process env overrides.

    Personal/production launchers pass a dedicated config file. Dropping the
    process environment source prevents inherited DATABASE_URL / LLM_ENABLED
    values from silently mixing environments.
    """

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: object,
        env_settings: object,
        dotenv_settings: object,
        file_secret_settings: object,
    ) -> tuple[object, ...]:
        return (init_settings, dotenv_settings, file_secret_settings)


def load_settings_from_file(
    env_file: str | Path,
    *,
    app_env: str | None = None,
) -> Settings:
    """Load settings only from ``env_file`` (plus explicit init overrides)."""

    path = Path(env_file)
    if not path.is_file():
        raise FileNotFoundError(f"settings env file not found: {path}")
    kwargs: dict[str, object] = {
        "_env_file": str(path),
        "_env_file_encoding": "utf-8",
    }
    if app_env is not None:
        kwargs["app_env"] = app_env
    return _ExplicitFileSettings(**kwargs)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
