"""Load personal resume/pack text from the gitignored private/ folder."""
from __future__ import annotations

import importlib.util
from functools import lru_cache
from pathlib import Path

TEXT_PATH = Path(__file__).resolve().parents[2] / "private" / "profile_text.py"


@lru_cache(maxsize=1)
def profile_text():
    if not TEXT_PATH.exists():
        raise SystemExit("Missing private/profile_text.py. Unzip your private profile files into the repo root.")
    spec = importlib.util.spec_from_file_location("private_profile_text", TEXT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
