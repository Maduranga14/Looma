"""Application settings loaded from environment variables."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_ROOT = Path(__file__).resolve().parent.parent.parent
ALLOWED_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
ALLOWED_LOG_LEVELS = frozenset({"CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"})


class Settings(BaseSettings):
    """Configuration for the local Looma FastAPI backend."""

    app_name: str = "Looma Backend"
    app_version: str = "0.1.0"
    environment: Literal["production", "development", "test"] = "production"
    host: str = "127.0.0.1"
    port: int = 8000
    log_level: str = "INFO"
    data_dir: Path = Field(default_factory=lambda: BACKEND_ROOT / "data")
    database_url: str | None = None
    api_token: str | None = None
    allow_unauthenticated: bool = False
    job_execution_enabled: bool = True
    job_max_concurrency: int = 1
    job_poll_interval_seconds: float = 0.5
    job_shutdown_timeout_seconds: float = 5.0
    media_storage_dir: Path | None = None
    media_max_file_size_bytes: int = 500 * 1024 * 1024
    media_allowed_extensions: list[str] = Field(
        default_factory=lambda: [
            ".mp4",
            ".mov",
            ".mkv",
            ".webm",
            ".avi",
            ".mp3",
            ".wav",
            ".aac",
            ".m4a",
            ".flac",
        ]
    )
    ffmpeg_path: str | None = None
    ffprobe_path: str | None = None
    media_subprocess_timeout_seconds: float = 60.0
    thumbnail_timestamp_seconds: float = 1.0
    thumbnail_width: int = 360
    thumbnail_height: int = 640
    media_allowed_import_roots: list[Path] = Field(default_factory=list)
    media_tmp_cleanup_age_seconds: float = 3600.0
    media_subprocess_max_stdout_bytes: int = 10 * 1024 * 1024
    media_subprocess_max_stderr_bytes: int = 256 * 1024

    model_config = SettingsConfigDict(
        env_prefix="LOOMA_",
        env_file=str(BACKEND_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @field_validator("host")
    @classmethod
    def _validate_loopback_host(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in ALLOWED_LOOPBACK_HOSTS:
            raise ValueError(
                f"Host '{value}' is not permitted; only loopback hosts "
                f"{sorted(ALLOWED_LOOPBACK_HOSTS)} are allowed."
            )
        return normalized

    @field_validator("port")
    @classmethod
    def _validate_port(cls, value: int) -> int:
        if not 1 <= value <= 65535:
            raise ValueError("Port must be between 1 and 65535.")
        return value

    @field_validator("log_level")
    @classmethod
    def _validate_log_level(cls, value: str) -> str:
        normalized = value.strip().upper()
        if normalized not in ALLOWED_LOG_LEVELS:
            raise ValueError(
                f"Invalid log_level '{value}'. Expected one of {sorted(ALLOWED_LOG_LEVELS)}."
            )
        return normalized

    @field_validator("data_dir")
    @classmethod
    def _resolve_data_dir(cls, value: Path) -> Path:
        if not value.is_absolute():
            return (BACKEND_ROOT / value).resolve()
        return value.resolve()

    @field_validator("job_max_concurrency")
    @classmethod
    def _validate_job_max_concurrency(cls, value: int) -> int:
        if not 1 <= value <= 32:
            raise ValueError("job_max_concurrency must be between 1 and 32.")
        return value

    @field_validator("job_poll_interval_seconds")
    @classmethod
    def _validate_job_poll_interval(cls, value: float) -> float:
        if not 0.0 < value <= 60.0:
            raise ValueError("job_poll_interval_seconds must be > 0 and <= 60.")
        return value

    @field_validator("job_shutdown_timeout_seconds")
    @classmethod
    def _validate_job_shutdown_timeout(cls, value: float) -> float:
        if not 0.0 <= value <= 300.0:
            raise ValueError("job_shutdown_timeout_seconds must be between 0 and 300.")
        return value

    @field_validator("media_storage_dir")
    @classmethod
    def _resolve_media_storage_dir(cls, value: Path | None) -> Path | None:
        if value is None:
            return None
        if not value.is_absolute():
            return (BACKEND_ROOT / value).resolve()
        return value.resolve()

    @field_validator("media_max_file_size_bytes")
    @classmethod
    def _validate_media_max_size(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("media_max_file_size_bytes must be positive.")
        return value

    @field_validator("media_allowed_extensions")
    @classmethod
    def _normalize_media_extensions(cls, value: list[str]) -> list[str]:
        normalized: list[str] = []
        for ext in value:
            cleaned = ext.strip().lower()
            if not cleaned:
                continue
            if not cleaned.startswith("."):
                cleaned = f".{cleaned}"
            if cleaned not in normalized:
                normalized.append(cleaned)
        if not normalized:
            raise ValueError("media_allowed_extensions must contain at least one extension.")
        return normalized

    @field_validator("media_subprocess_timeout_seconds")
    @classmethod
    def _validate_media_timeout(cls, value: float) -> float:
        if not 0.0 < value <= 3600.0:
            raise ValueError("media_subprocess_timeout_seconds must be > 0 and <= 3600.")
        return value

    @field_validator("thumbnail_timestamp_seconds")
    @classmethod
    def _validate_thumbnail_ts(cls, value: float) -> float:
        if value < 0.0:
            raise ValueError("thumbnail_timestamp_seconds must be >= 0.")
        return value

    @field_validator("thumbnail_width", "thumbnail_height")
    @classmethod
    def _validate_thumbnail_dim(cls, value: int) -> int:
        if not 32 <= value <= 4096:
            raise ValueError("Thumbnail dimensions must be between 32 and 4096.")
        return value

    @field_validator("media_allowed_import_roots")
    @classmethod
    def _resolve_import_roots(cls, value: list[Path]) -> list[Path]:
        resolved: list[Path] = []
        for root in value:
            p = (BACKEND_ROOT / root).resolve() if not root.is_absolute() else root.resolve()
            if p not in resolved:
                resolved.append(p)
        return resolved

    @field_validator("media_tmp_cleanup_age_seconds")
    @classmethod
    def _validate_tmp_cleanup_age(cls, value: float) -> float:
        if value < 0.0:
            raise ValueError("media_tmp_cleanup_age_seconds must be >= 0.")
        return value

    @field_validator("media_subprocess_max_stdout_bytes", "media_subprocess_max_stderr_bytes")
    @classmethod
    def _validate_stream_limit(cls, value: int) -> int:
        if value < 1024:
            raise ValueError("Subprocess stream byte limits must be at least 1024 bytes.")
        return value

    @model_validator(mode="after")
    def _finalize_settings(self) -> "Settings":
        if self.media_storage_dir is None:
            self.media_storage_dir = (self.data_dir / "media").resolve()

        # Resolve database_url deterministically relative to BACKEND_ROOT.
        if not self.database_url:
            self.database_url = f"sqlite:///{(self.data_dir / 'looma.db').as_posix()}"
        elif self.database_url.startswith("sqlite:///"):
            raw_path = self.database_url.removeprefix("sqlite:///")
            if raw_path and raw_path != ":memory:":
                db_path = Path(raw_path)
                if not db_path.is_absolute():
                    db_path = (BACKEND_ROOT / db_path).resolve()
                self.database_url = f"sqlite:///{db_path.as_posix()}"

        # Enforce fail-closed authentication policy.
        if self.environment == "production" and self.allow_unauthenticated:
            raise ValueError("allow_unauthenticated cannot be enabled in production.")

        if not self.allow_unauthenticated and (
            self.api_token is None or not self.api_token.strip()
        ):
            raise ValueError(
                "LOOMA_API_TOKEN must be configured unless allow_unauthenticated=True "
                "in a non-production environment."
            )

        return self

    @property
    def sqlite_db_path(self) -> Path | None:
        """Return the filesystem path if database_url points to a local SQLite file."""
        if not self.database_url:
            return None
        prefix = "sqlite:///"
        if not self.database_url.startswith(prefix):
            return None
        raw_path = self.database_url.removeprefix(prefix)
        if raw_path in ("", ":memory:"):
            return None
        return Path(raw_path)


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
