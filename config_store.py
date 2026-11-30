from __future__ import annotations

import os
from pathlib import Path


class ConfigError(ValueError):
    pass


def default_project_root() -> Path:
    configured = os.environ.get("DAMAI_PROJECT_ROOT")
    if configured:
        return Path(configured).expanduser().resolve()
    return Path(__file__).resolve().parent
