"""Configuration loader for targets.yaml."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_PATH = Path("config/targets.yaml")


def load_config(path: str | Path = DEFAULT_CONFIG_PATH) -> dict[str, Any]:
    cfg_path = Path(path)
    if not cfg_path.exists():
        raise FileNotFoundError(f"Configuration file not found: {cfg_path}")
    with cfg_path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if not isinstance(data, dict):
        raise ValueError(f"Invalid YAML root in {cfg_path}; expected mapping.")
    # Local, gitignored personal facts override the generic public profile
    private = ROOT / "private" / "profile.yaml"
    if cfg_path.resolve() == Path(DEFAULT_CONFIG_PATH).resolve() and private.exists():
        data.update(yaml.safe_load(private.read_text(encoding="utf-8")))
    return data
