"""Exercise rule-based Agent bindings through the real local API and engines."""

import json
import os
import shutil
from pathlib import Path

import pytest
import yaml

from trafficverse.agent_harness.headless import run_headless
from trafficverse.agent_harness.shadow import run_shadow

ROOT = Path(__file__).resolve().parents[3]
pytestmark = [pytest.mark.integration, pytest.mark.traffic]


def _sandbox(tmp_path: Path, scene: str) -> None:
    # Reference the base manifest in place. Only the small lab package and
    # generated runs live inside this test's isolated simulation repository.
    scenario = Path("configs/scenarios/core-run-town04.yaml")
    base = yaml.safe_load((ROOT / scenario).read_text(encoding="utf-8"))
    base["map_registration"]["manifest"] = str(ROOT / base["map_registration"]["manifest"])
    (tmp_path / scenario).parent.mkdir(parents=True)
    (tmp_path / scenario).write_text(yaml.safe_dump(base), encoding="utf-8")
    directory = Path("configs/maps") / scene
    shutil.copytree(ROOT / directory, tmp_path / directory)


@pytest.mark.parametrize(
    "engine",
    [
        "highway",
        pytest.param(
            "sumo",
            marks=pytest.mark.skipif(
                os.getenv("TRAFFICVERSE_SUMO_PACKAGE_INTEGRATION") != "1"
                or shutil.which("sumo") is None,
                reason="requires real SUMO",
            ),
        ),
    ],
)
def test_real_vehicles_diverge_and_scheduled_driver_skips_intermediate_steps(
    tmp_path: Path, engine: str
) -> None:
    config = yaml.safe_load((ROOT / "configs/headless.rules.yaml").read_text(encoding="utf-8"))
    _sandbox(tmp_path, config["map_id"])
    config["engine"] = engine
    config["max_steps"] = 21
    config["bindings"] = [
        {
            "name": identifier,
            "vehicle_ids": [identifier],
            "wrapper": f"trafficverse.agent_harness.models.rules:{wrapper}",
            "decision_interval_ms": period,
        }
        for identifier, wrapper, period in (
            ("tail", "EcoDriver", 0),
            ("trail", "BalancedDriver", 0),
            ("ego", "SwiftDriver", 0),
            ("courier", "BalancedDriver", 150),
        )
    ]
    path = tmp_path / "run.yaml"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    assert run_headless(path, tmp_path) == 0
    archive = next((tmp_path / "artifacts/headless").glob("*/steps.jsonl"))
    steps = [json.loads(line) for line in archive.read_text(encoding="utf-8").splitlines()]
    assert [s["response"]["simulation_time_ms"] for s in steps] == list(range(50, 1051, 50))
    assert not steps[0]["request"]["actions"]
    for index, step in enumerate(steps[1:]):
        active = {action["vehicle_id"] for action in step["request"]["actions"]}
        expected = {"tail", "trail", "ego"}
        if index % 3 == 0:
            expected.add("courier")
        assert active == expected
        assert not any(
            event["event_type"] == "vehicle.control.rejected"
            for event in step["response"]["events"]
        )
    speeds = {
        obs["ego"]["vehicle_id"]: obs["ego"]["speed_mps"]
        for obs in steps[-1]["response"]["observations"]
    }
    assert speeds["tail"] < speeds["trail"] < speeds["ego"]
    assert speeds["ego"] - speeds["tail"] > 0.5

    # Replaying exactly the recorded ego driver must recover every request.
    # Running another driver over these observations must produce differences.
    original = archive.read_bytes()
    config["bindings"] = [config["bindings"][2]]
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    for candidate, expected_match in ((path, True), (ROOT / "configs/headless.rules.yaml", False)):
        output = tmp_path / ("same" if expected_match else "alternative")
        assert run_shadow(trace=archive, agent_config=candidate, output=output) == 0
        summary = next(output.glob("*/summary.json"))
        report = json.loads(summary.read_text(encoding="utf-8"))
        assert report["frames"] == report["observations"] == 20
        assert report["trace"]["invalid_lines"] == report["failed_frames"] == 0
        assert report["recorded_coverage"] == report["shadow_coverage"] == 1
        assert (report["identical"] == 20) is expected_match
        assert archive.read_bytes() == original
