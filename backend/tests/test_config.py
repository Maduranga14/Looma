"""Tests for configuration validation, loopback enforcement, and deterministic paths."""

import importlib
import sys
from pathlib import Path
from typing import Any, cast

import pytest
from pydantic import ValidationError

from app.core.config import BACKEND_ROOT, Settings


def _make_settings(**kwargs: Any) -> Settings:
    return cast(Any, Settings)(_env_file=None, **kwargs)


def test_production_requires_api_token() -> None:
    with pytest.raises(ValidationError):
        _make_settings(environment="production", api_token=None)

    with pytest.raises(ValidationError):
        _make_settings(environment="production", api_token="   ")


def test_insecure_mode_forbidden_in_production() -> None:
    with pytest.raises(ValidationError):
        _make_settings(
            environment="production",
            allow_unauthenticated=True,
            api_token=None,
        )


def test_explicit_dev_or_test_mode_allows_unauthenticated() -> None:
    settings = _make_settings(
        environment="test",
        allow_unauthenticated=True,
        api_token=None,
    )
    assert settings.allow_unauthenticated is True


@pytest.mark.parametrize("host", ["127.0.0.1", "::1", "localhost", " LOCALHOST "])
def test_loopback_hosts_accepted(host: str) -> None:
    settings = _make_settings(environment="test", allow_unauthenticated=True, host=host)
    assert settings.host in {"127.0.0.1", "::1", "localhost"}


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.50", "10.0.0.1", "example.com"])
def test_non_loopback_hosts_rejected(host: str) -> None:
    with pytest.raises(ValidationError):
        _make_settings(environment="test", allow_unauthenticated=True, host=host)


@pytest.mark.parametrize("port", [0, -1, 65536])
def test_invalid_port_rejected(port: int) -> None:
    with pytest.raises(ValidationError):
        _make_settings(environment="test", allow_unauthenticated=True, port=port)


def test_log_level_validated_and_normalized() -> None:
    settings = _make_settings(
        environment="test",
        allow_unauthenticated=True,
        log_level="debug",
    )
    assert settings.log_level == "DEBUG"

    with pytest.raises(ValidationError):
        _make_settings(
            environment="test",
            allow_unauthenticated=True,
            log_level="TRACE",
        )


def test_database_path_deterministic_across_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    settings = _make_settings(
        environment="test",
        allow_unauthenticated=True,
        data_dir=Path("custom_data"),
    )
    expected_dir = (BACKEND_ROOT / "custom_data").resolve()
    assert settings.data_dir == expected_dir
    assert settings.sqlite_db_path == expected_dir / "looma.db"


def test_importing_app_main_has_no_filesystem_side_effect() -> None:
    data_dir = BACKEND_ROOT / "data"
    existed_before = data_dir.exists()

    sys.modules.pop("app.main", None)
    main_module = importlib.import_module("app.main")
    assert hasattr(main_module, "create_app")
    if not existed_before:
        assert not data_dir.exists()
