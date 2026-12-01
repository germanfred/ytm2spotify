"""Settings and file locations.

Everything lives in one folder (default ~/.ytm2spotify) so it's easy to find,
back up or delete. Override with the YTM2SPOTIFY_HOME environment variable.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

DEFAULT_MODEL = "claude-haiku-5-5"
ESCALATION_MODEL = "claude-sonnet-5-5"
KEYCHAIN_SERVICE = "ytm2spotify-anthropic"


def home() -> Path:
    path = Path(os.environ.get("YTM2SPOTIFY_HOME", Path.home() / ".ytm2spotify"))
    path.mkdir(parents=True, exist_ok=True)
    return path


def config_path() -> Path:
    return home() / "config.json"


def spotify_token_path() -> Path:
    return home() / "spotify_token.json"


def ytm_auth_path() -> Path:
    return home() / "ytmusic_auth.json"


def db_path() -> Path:
    return home() / "cache.sqlite"


def _write_private(path: Path, text: str) -> None:
    path.write_text(text)
    try:
        path.chmod(0o600)
    except OSError:
        pass


def load() -> dict:
    path = config_path()
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text())
    except json.JSONDecodeError:
        return {}


def save(cfg: dict) -> None:
    _write_private(config_path(), json.dumps(cfg, indent=2))


def write_json_private(path: Path, data: dict) -> None:
    _write_private(path, json.dumps(data, indent=2))


# Anthropic API key: environment variable first, then the macOS Keychain,
# then (on other systems) the private config file.

def _has_keychain() -> bool:
    return sys.platform == "darwin" and shutil.which("security") is not None


def get_anthropic_key(cfg: dict | None = None) -> str | None:
    key = os.environ.get("ANTHROPIC_API_KEY")
    if key:
        return key.strip()
    if _has_keychain():
        try:
            out = subprocess.run(
                ["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-w"],
                capture_output=True, text=True, check=False,
            )
            if out.returncode == 0 and out.stdout.strip():
                return out.stdout.strip()
        except OSError:
            pass
    cfg = cfg if cfg is not None else load()
    return cfg.get("anthropic_api_key")


def store_anthropic_key(key: str) -> str:
    """Save the key somewhere sensible and say where."""
    if _has_keychain():
        result = subprocess.run(
            ["security", "add-generic-password", "-a", "ytm2spotify",
             "-s", KEYCHAIN_SERVICE, "-w", key, "-U"],
            capture_output=True, text=True, check=False,
        )
        if result.returncode == 0:
            return "your macOS Keychain"
    cfg = load()
    cfg["anthropic_api_key"] = key
    save(cfg)
    return str(config_path())
