"""Explicit, non-executing configuration loading."""

import json
from pathlib import Path

from .errors import ConfigurationError


def load_config(value):
    if isinstance(value, dict):
        return dict(value)
    try:
        path = Path(value)
        payload = path.read_text(encoding="utf-8")
        if path.suffix.lower() in {".yaml", ".yml"}:
            try:
                import yaml
            except ImportError as exc:
                raise ConfigurationError("Install chunk-embed[yaml] to load YAML") from exc
            result = yaml.safe_load(payload)
        else:
            result = json.loads(payload)
        if not isinstance(result, dict):
            raise ConfigurationError("Configuration must be an object")
        return result
    except (OSError, ValueError, TypeError) as exc:
        raise ConfigurationError("Cannot load SDK configuration") from exc
