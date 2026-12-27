import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict
from pydantic_settings.sources import EnvSettingsSource

MODEL_PROFILE_KEY_RE = re.compile(r"^[a-z][a-z0-9_-]{1,63}$")
RESERVED_MODEL_PROFILE_KEYS = frozenset({"default"})


class UnknownModelProfileError(KeyError):
    """Raised when a requested model profile key is not configured on this server."""


def format_settings_error(error: ValidationError) -> str:
    """Format a Pydantic ValidationError using only locations and messages (never input values)."""
    parts: list[str] = []
    for item in error.errors(include_url=False, include_input=False):
        loc = ".".join(str(segment) for segment in item.get("loc", ())) or "settings"
        msg = str(item.get("msg") or "Invalid value")
        parts.append(f"{loc}: {msg}")
    return "; ".join(parts) or "Invalid Markov configuration."


def _deep_update(base: dict[str, Any], update: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in update.items():
        if (
            key != "model_profiles"
            and key in merged
            and isinstance(merged[key], dict)
            and isinstance(value, dict)
        ):
            merged[key] = _deep_update(merged[key], value)
        else:
            merged[key] = value
    return merged


class _ReplaceModelProfilesSource(PydanticBaseSettingsSource):
    """Combine settings sources so `model_profiles` uses replacement, never cross-source merging.

    Evaluates sources from highest to lowest priority and skips parsing lower-priority
    `MARKOV_MODEL_PROFILES` values once a higher-priority source defines `model_profiles`.
    """

    def __init__(
        self,
        settings_cls: type[BaseSettings],
        sources: tuple[PydanticBaseSettingsSource, ...],
    ) -> None:
        super().__init__(settings_cls)
        self._sources = sources

    def get_field_value(self, field: Any, field_name: str) -> tuple[Any, str, bool]:
        return None, field_name, False

    def __call__(self) -> dict[str, Any]:
        resolved_profiles = False
        per_source: list[dict[str, Any]] = []
        for source in self._sources:
            if resolved_profiles:
                if isinstance(source, EnvSettingsSource):
                    source.env_vars = {
                        key: val
                        for key, val in source.env_vars.items()
                        if key.casefold() != "markov_model_profiles"
                    }
                orig_get = source.get_field_value

                def _skip_model_profiles(
                    field: Any,
                    field_name: str,
                    _orig: Any = orig_get,
                ) -> tuple[Any, str, bool]:
                    if field_name == "model_profiles":
                        return None, field_name, False
                    return _orig(field, field_name)

                source.get_field_value = _skip_model_profiles  # type: ignore[method-assign]
            data = source()
            if data and "model_profiles" in data:
                if resolved_profiles:
                    data = {key: val for key, val in data.items() if key != "model_profiles"}
                else:
                    resolved_profiles = True
            if data:
                per_source.append(data)
        merged: dict[str, Any] = {}
        for data in reversed(per_source):
            merged = _deep_update(merged, data)
        return merged


class ModelProfileConfig(BaseModel):
    """One server-configured hosted model profile (ADR 0002).

    Endpoints, credentials, model IDs, token caps, and pricing come only from
    server configuration; omitted fields inherit from the instance default.
    """

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    label: str | None = Field(default=None, min_length=1, max_length=120)
    model_name: str = Field(min_length=1, max_length=200)
    provider: Literal["openai", "mock"] | None = None
    base_url: str | None = Field(default=None, min_length=1, max_length=2000)
    api_key: str | None = Field(default=None, repr=False)
    timeout_seconds: int | None = Field(default=None, ge=5, le=1800)
    max_tokens: int | None = Field(default=None, ge=256, le=32768)
    input_price_per_million: float | None = Field(default=None, ge=0)
    output_price_per_million: float | None = Field(default=None, ge=0)

    @field_validator("label", "model_name", "base_url", mode="before")
    @classmethod
    def strip_text(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator("base_url")
    @classmethod
    def http_base_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("Model profile base_url must be an http:// or https:// URL.")
        return value


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="MARKOV_",
        env_file=".env",
        extra="ignore",
        env_ignore_empty=True,
        hide_input_in_errors=True,
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (
            _ReplaceModelProfilesSource(
                settings_cls,
                (init_settings, env_settings, dotenv_settings, file_secret_settings),
            ),
        )

    def __init__(self, **values: Any) -> None:
        # pydantic-settings uses dotenv_values(), which bypasses python-dotenv's
        # opt-out. Apply the same flag before any dotenv source reads a file.
        if os.environ.get("PYTHON_DOTENV_DISABLED", "").casefold() in {
            "1",
            "true",
            "t",
            "yes",
            "y",
        }:
            values["_env_file"] = None
        super().__init__(**values)

    host: str = "127.0.0.1"
    port: int = Field(default=8000, ge=1, le=65535)
    app_url: str = "http://localhost:8000"
    data_dir: Path = Path(".markov")
    web_dist: Path | None = None
    database_url: str = "sqlite:///.markov/markov.db"
    cookie_secure: bool = False
    allowed_origins: list[str] = [
        "http://localhost:8000",
        "http://127.0.0.1:8000",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ]
    allow_registration: bool = True
    demo_enabled: bool = False
    session_hours: int = Field(default=168, ge=1, le=720)
    model_provider: Literal["openai", "mock"] = "openai"
    model_base_url: str = "http://localhost:11445/v1"
    model_name: str = "muse-spark-bf16"
    model_api_key: str = Field(default="", repr=False)
    model_timeout_seconds: int = Field(default=180, ge=5, le=1800)
    model_max_tokens: int = Field(default=8192, ge=256, le=32768)
    model_input_price_per_million: float | None = Field(default=None, ge=0)
    model_output_price_per_million: float | None = Field(default=None, ge=0)
    model_profiles: dict[str, ModelProfileConfig] = Field(default_factory=dict)
    context_max_chars: int = Field(default=48000, ge=2000, le=256000)
    embedded_worker: bool = True
    worker_concurrency: int = Field(default=2, ge=1, le=16)
    worker_poll_seconds: float = Field(default=2, ge=0.1, le=60)
    lease_seconds: int = Field(default=60, ge=10, le=600)
    runner_offline_seconds: int = Field(default=60, ge=10, le=600)
    max_queued_tasks: int = Field(default=30, ge=1, le=1000)
    max_file_bytes: int = Field(default=524288, ge=1024, le=4194304)
    max_checkpoint_bytes: int = Field(default=4194304, ge=1024, le=16777216)
    max_attachment_bytes: int = Field(default=10 * 1024 * 1024, ge=1024, le=32 * 1024 * 1024)
    max_attachments_per_message: int = Field(default=8, ge=1, le=16)
    max_attachment_total_bytes: int = Field(default=20 * 1024 * 1024, ge=1024, le=64 * 1024 * 1024)
    wait_max_seconds: float = Field(default=25.0, ge=1.0, le=60.0)
    # Fallback poll interval for deployments where the in-process broker may miss
    # a commit (multi-process PostgreSQL). The broker wakes waiters immediately otherwise.
    wait_poll_interval_seconds: float = Field(default=5.0, ge=0.1, le=30.0)
    max_fleets_per_user: int = Field(default=5, ge=1, le=20)
    max_fleet_members: int = Field(default=8, ge=1, le=20)
    max_fleet_tasks_per_checkpoint: int = Field(default=20, ge=1, le=200)
    fleet_pool_max_items: int = Field(default=20, ge=1, le=100)
    fleet_pool_max_chars: int = Field(default=40000, ge=2000, le=200000)
    fleet_default_auto_accept_analysis: bool = True
    fleet_default_auto_accept_experiment: Literal[False] = False
    fleet_max_delegation_depth: int = Field(default=1, ge=0, le=1)
    standing_evaluator: bool = True
    standing_poll_seconds: float = Field(default=1.0, ge=0.05, le=60.0)
    standing_sweep_seconds: float = Field(default=180.0, ge=1.0, le=3600.0)
    standing_max_firings_per_rule: int = Field(default=10, ge=1, le=10)
    standing_default_lifetime_days: int = Field(default=7, ge=1, le=30)
    standing_max_lifetime_days: int = Field(default=30, ge=1, le=30)
    standing_max_firings_per_rule_per_hour: int = Field(default=6, ge=1, le=6)
    standing_max_firings_per_creator_per_hour: int = Field(default=20, ge=1, le=500)
    standing_max_consecutive_failures: int = Field(default=3, ge=1, le=3)
    standing_max_active_per_workspace: int = Field(default=10, ge=1, le=200)
    standing_max_active_per_project: int = Field(default=50, ge=1, le=1000)
    # Slack app v1 transport (server-only credentials; never exposed in public responses or manifests).
    slack_bot_token: str = Field(default="", repr=False)
    slack_signing_secret: str = Field(default="", repr=False)
    slack_app_token: str = Field(default="", repr=False)
    slack_socket_mode: bool = False
    slack_api_base_url: str = "https://slack.com/api"

    @field_validator("slack_api_base_url")
    @classmethod
    def valid_slack_api_base_url(cls, value: str) -> str:
        cleaned = value.strip()
        parsed = urlsplit(cleaned)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("slack_api_base_url must be an http:// or https:// URL.")
        return cleaned.rstrip("/")

    @field_validator("model_profiles")
    @classmethod
    def valid_model_profile_keys(
        cls, value: dict[str, ModelProfileConfig]
    ) -> dict[str, ModelProfileConfig]:
        for key in value:
            if key in RESERVED_MODEL_PROFILE_KEYS or not MODEL_PROFILE_KEY_RE.fullmatch(key):
                raise ValueError(
                    f"Invalid model profile key {key!r}. Keys must match "
                    "^[a-z][a-z0-9_-]{1,63}$ and cannot be 'default'."
                )
        return value

    def resolve_model_profile(self, profile_key: str | None) -> "Settings":
        """Return effective Settings for a hosted seat's profile key (None = instance default)."""
        if profile_key is None:
            return self
        profile = self.model_profiles.get(profile_key)
        if profile is None:
            raise UnknownModelProfileError(profile_key)
        update: dict[str, Any] = {
            "model_name": profile.model_name,
            "model_provider": (
                profile.provider if profile.provider is not None else self.model_provider
            ),
            "model_base_url": (
                profile.base_url if profile.base_url is not None else self.model_base_url
            ),
            "model_api_key": (
                profile.api_key
                if "api_key" in profile.model_fields_set and profile.api_key is not None
                else self.model_api_key
            ),
            "model_timeout_seconds": (
                profile.timeout_seconds
                if profile.timeout_seconds is not None
                else self.model_timeout_seconds
            ),
            "model_max_tokens": (
                profile.max_tokens if profile.max_tokens is not None else self.model_max_tokens
            ),
            "model_input_price_per_million": (
                profile.input_price_per_million
                if "input_price_per_million" in profile.model_fields_set
                else self.model_input_price_per_million
            ),
            "model_output_price_per_million": (
                profile.output_price_per_million
                if "output_price_per_million" in profile.model_fields_set
                else self.model_output_price_per_million
            ),
        }
        return self.model_copy(update=update)

    def has_real_model_profile(self) -> bool:
        """Whether any configured hosted model profile calls a non-mock endpoint."""
        return any(
            self.resolve_model_profile(key).model_provider != "mock" for key in self.model_profiles
        )

    def public_model_profiles(self) -> list[dict[str, Any]]:
        """Safe public metadata for GET /v1/config; never exposes api_key or base_url."""
        items: list[dict[str, Any]] = []
        for key, profile in self.model_profiles.items():
            effective = self.resolve_model_profile(key)
            items.append(
                {
                    "key": key,
                    "label": profile.label or effective.model_name,
                    "model_name": effective.model_name,
                    "provider": effective.model_provider,
                    "max_tokens": effective.model_max_tokens,
                }
            )
        return items


@lru_cache
def get_settings() -> Settings:
    return Settings()
