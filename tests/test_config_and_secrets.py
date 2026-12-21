"""Tests for strict config parsing, secret resolution, redaction, and logging."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

from core import config, secrets
from core.logging import configure_logging


def test_parse_bool_strict() -> None:
    assert config.parse_bool("ON") is True
    assert config.parse_bool(" true ") is True
    assert config.parse_bool("0") is False
    assert config.parse_bool("off") is False
    assert config.parse_bool("", default=True) is True
    with pytest.raises(ValueError, match="Invalid boolean"):
        config.parse_bool("maybe", key="FLAG")


def test_agent_config_env_overrides() -> None:
    cfg = config.AgentConfig.from_sources(
        slug="iris",
        environ={
            "IRIS_ENV": "production",
            "IRIS_VOICE": "spicy",
            "IRIS_POST_REVIEWS": "true",
            "IRIS_CLAUDE_CLI": "false",
            "IRIS_LLM_PROVIDER": "anthropic",
        },
    )
    assert cfg.is_prod is True
    assert cfg.voice == "spicy"
    assert cfg.post_reviews is True
    assert cfg.enable_claude_cli is False
    assert cfg.llm.api_key_env("IRIS") == "IRIS_ANTHROPIC_API_KEY"


def test_secret_resolution_order_and_permissions() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        cred_dir = root / "creds"
        cred_dir.mkdir()
        (cred_dir / "MY_KEY").write_text("from-systemd\n", encoding="utf-8")

        file_secret = root / "file.secret"
        file_secret.write_text("from-file\n", encoding="utf-8")
        os.chmod(file_secret, 0o600)

        assert secrets.get_secret(
            "MY_KEY",
            environ={
                "CREDENTIALS_DIRECTORY": str(cred_dir),
                "MY_KEY_FILE": str(file_secret),
                "MY_KEY": "from-env",
            },
        ) == "from-systemd"

        assert secrets.get_secret(
            "MY_KEY",
            environ={"MY_KEY_FILE": str(file_secret), "MY_KEY": "from-env"},
        ) == "from-file"

        os.chmod(file_secret, 0o644)
        with pytest.raises(PermissionError, match="world-readable"):
            secrets.get_secret("MY_KEY", environ={"MY_KEY_FILE": str(file_secret)})


def test_redact_and_scrubbed_env() -> None:
    raw = "key=sk-ant-api03-1234567890abcdefg token=xoxb-1234567890-abcdef"
    cleaned = secrets.redact(raw)
    assert "sk-ant" not in cleaned
    assert "xoxb-" not in cleaned
    assert "[REDACTED]" in cleaned

    env = secrets.scrubbed_env(
        base_env={
            "PATH": "/usr/bin",
            "ANTHROPIC_API_KEY": "sk-secret",
            "SLACK_BOT_TOKEN": "xoxb-secret",
            "GITHUB_APP_ID": "123",
        }
    )
    assert env == {"PATH": "/usr/bin"}


def test_is_secret_path_handles_dotfiles() -> None:
    assert secrets.is_secret_path(".env") is True
    assert secrets.is_secret_path("./.env.local") is True
    assert secrets.is_secret_path(".env.example") is False
    assert secrets.is_secret_path("app/.ssh/id_ed25519") is True
    assert secrets.is_secret_path("src/main.py") is False


def test_rotating_json_logger_redacts() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        log_path = Path(tmp) / "iris.jsonl"
        logger = configure_logging(file_path=log_path, max_bytes=4096, backup_count=2)
        logger.info("leaked sk-1234567890abcdefghij")
        text = log_path.read_text(encoding="utf-8")
        assert "sk-123456" not in text
        assert "[REDACTED]" in text
