"""Pack the same local, dependency-free web viewer for desktop, browser and offline CLI."""

from __future__ import annotations

import json
from pathlib import Path
from typing import get_args

from trafficverse.domain.models.driving_policy import PolicyName
from trafficverse.domain.models.strategy_lab import MAX_LAB_DRIVERS, LabReport, LabSpec


class LabPage:
    def __init__(self, directory: Path) -> None:
        self._directory = directory

    def render(self, defaults: LabSpec, report: LabReport | None, language: str) -> str:
        def asset(name: str) -> str:
            return (self._directory / name).read_text(encoding="utf-8")

        template = asset("index.html")
        script = "\n".join(
            asset(name)
            for name in ("locales.js", "graphics.js", "insights.js", "policy-picker.js", "lab.js")
        )
        html = template.replace("<!--lab:css-->", asset("lab.css")).replace(
            "/*lab:script*/",
            script,
        )
        payload = report.model_dump_json() if report else "null"
        catalog = json.dumps({"choices": get_args(PolicyName), "limit": MAX_LAB_DRIVERS})
        # HTML parses raw </script> even inside a JSON string or application/json node.
        return (
            html.replace("{{language}}", "en" if language == "en" else "zh-CN")
            .replace("{{policies}}", catalog)
            .replace("{{defaults}}", defaults.model_dump_json().replace("<", "\\u003c"))
            .replace("{{report}}", payload.replace("<", "\\u003c"))
        )
