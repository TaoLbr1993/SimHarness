"""User-editable comparison settings for CLI and desktop defaults."""

from pathlib import Path

import yaml

from trafficverse.domain.models.strategy_lab import LabSpec


def load_lab_spec(path: Path) -> LabSpec:
    try:
        return LabSpec.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    except (OSError, yaml.YAMLError) as error:
        raise ValueError(f"Could not read lab settings from {path}") from error
