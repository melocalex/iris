"""Pluggable secret resolution replacing duplicated plaintext .env files.

Resolution order (highest priority wins):
1. systemd `LoadCredentialEncrypted` / `CREDENTIALS_DIRECTORY/<name>`
2. Explicit file pointer `<NAME>_FILE=/path/to/secret` (must not be world-readable on POSIX)
3. Process environment `<NAME>` (populated by `sops exec-env`, `op run`, `infisical run`, Vault Agent, Docker, or K8s)
4. Optional macOS Keychain (`security find-generic-password`) when `IRIS_USE_KEYCHAIN=true`

Also centralizes secret redaction and subprocess environment scrubbing so API keys and bot tokens
never leak into logs or isolated CLI subprocesses (e.g. Claude Code, Open Code Review).
"""
from __future__ import annotations

import os
import re
import stat
import subprocess
import sys
from pathlib import Path

SECRET_ENV_PATTERNS = (
    "TOKEN",
    "SECRET",
    "API_KEY",
    "PRIVATE_KEY",
    "PASSWORD",
    "WEBHOOK_URL",
    "CREDENTIALS",
)

SECRET_PREFIXES = (
    "SLACK_",
    "DISCORD_",
    "TELEGRAM_",
    "GITHUB_APP",
    "ANTHROPIC_",
    "OPENROUTER_",
    "OPENAI_",
    "GRAFANA_",
    "JINA_",
    "VAULT_",
)

SECRET_VALUE_PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}"),  # OpenAI, Anthropic (sk-ant-), OpenRouter (sk-or-)
    re.compile(r"\bAIza[0-9A-Za-z_\-]{35}"),  # Google / Gemini API keys
    re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}"),
    re.compile(r"\bxapp-[A-Za-z0-9\-]{10,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bglsa_[A-Za-z0-9_]{16,}"),
    re.compile(r"\b\d{8,12}:AA[A-Za-z0-9_\-]{30,}"),  # Telegram bot token
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
)

SECRET_PATH_GLOBS = (
    "**/.env",
    "**/.env.*",
    "**/.envrc",
    "**/.npmrc",
    "**/.netrc",
    "**/.pypirc",
    "**/*.pem",
    "**/*.p12",
    "**/*.pfx",
    "**/*.jks",
    "**/*.keystore",
    "**/*.key",
    "**/*.tfvars",
    "**/*.tfvars.json",
    "**/id_rsa*",
    "**/id_ed25519*",
    "**/id_ecdsa*",
    "**/.aws/**",
    "**/.ssh/**",
    "**/.config/gh/**",
    "**/secrets/**",
    "**/*.db",
    "**/*.db-wal",
)


def is_secret_env_name(name: str) -> bool:
    upper = name.upper()
    if upper.startswith(SECRET_PREFIXES):
        return True
    return any(tok in upper for tok in SECRET_ENV_PATTERNS)


def is_secret_path(path: str) -> bool:
    norm = path.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    norm = norm.lstrip("/")
    parts = norm.split("/")
    base = parts[-1].lower()
    if base == ".env" or (base.startswith(".env.") and base != ".env.example"):
        return True
    if any(p in (".ssh", ".aws", "secrets", ".gnupg") for p in parts):
        return True
    if base.endswith((".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".tfvars")):
        return True
    if base.startswith(("id_rsa", "id_ed25519", "id_ecdsa")):
        return True
    if base in (".npmrc", ".netrc", ".pypirc", ".envrc", "credentials.json", "service-account.json"):
        return True
    return False


def _read_private_file(path: Path) -> str:
    if os.name == "posix":
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode & 0o004:
            raise PermissionError(f"Secret file {path} is world-readable (mode {oct(mode)}); chmod 600 it")
    return path.read_text(encoding="utf-8").strip()


def _read_keychain(name: str, service: str = "iris-agent") -> str | None:
    if sys.platform != "darwin":
        return None
    proc = subprocess.run(
        ["security", "find-generic-password", "-s", service, "-a", name, "-w"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    return proc.stdout.strip() if proc.returncode == 0 and proc.stdout.strip() else None


def get_secret(
    name: str,
    *,
    default: str | None = None,
    required: bool = False,
    service: str = "iris-agent",
    environ: dict[str, str] | None = None,
) -> str | None:
    """Resolve a secret without ever logging its value."""
    env_map = os.environ if environ is None else environ

    # 1. systemd LoadCredential / LoadCredentialEncrypted
    creds_dir = env_map.get("CREDENTIALS_DIRECTORY")
    if creds_dir:
        cred_path = Path(creds_dir) / name
        if cred_path.is_file():
            val = cred_path.read_text(encoding="utf-8").strip()
            if val:
                return val

    # 2. Explicit *_FILE pointer (Docker/K8s secrets)
    file_pointer = env_map.get(f"{name}_FILE")
    if file_pointer:
        p = Path(file_pointer)
        if not p.is_file():
            raise FileNotFoundError(f"Secret file referenced by {name}_FILE does not exist: {p}")
        return _read_private_file(p)

    # 3. Direct environment (sops exec-env, op run, infisical, Vault Agent)
    if env_map.get(name):
        return env_map[name]

    # 4. Optional OS keychain (macOS dev machines)
    if env_map.get("IRIS_USE_KEYCHAIN", "").strip().lower() in ("1", "true", "yes", "on"):
        kc = _read_keychain(name, service=service)
        if kc:
            return kc

    if required:
        raise RuntimeError(
            f"Missing required secret {name!r}. Provide via systemd credential, {name}_FILE, "
            f"secret injector (sops/op/infisical/Vault), or environment variable."
        )
    return default


def redact(text: str, extra_secrets: tuple[str, ...] = ()) -> str:
    """Scrub known credential shapes and caller-provided secret values from text."""
    out = text or ""
    for pat in SECRET_VALUE_PATTERNS:
        out = pat.sub("[REDACTED]", out)
    for sec in extra_secrets:
        if sec and len(sec) >= 6:
            out = out.replace(sec, "[REDACTED]")
    return out


def scrubbed_env(
    *,
    allow: tuple[str, ...] = ("PATH", "HOME", "LANG", "LC_ALL", "TERM", "TZ", "TMPDIR"),
    extra: dict[str, str] | None = None,
    base_env: dict[str, str] | None = None,
) -> dict[str, str]:
    """Return a minimal environment for isolated subprocesses (no tokens, no API keys, no bot creds)."""
    src = os.environ if base_env is None else base_env
    clean = {k: src[k] for k in allow if k in src}
    if extra:
        clean.update(extra)
    return clean
