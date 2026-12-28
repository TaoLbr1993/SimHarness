from __future__ import annotations

import csv
import json
from pathlib import Path
from uuid import UUID

import pytest
import yaml

from trafficverse.agent_harness import shadow, shadow_trace
from trafficverse.agent_harness.context import AgentInput
from trafficverse.agent_harness.shadow import run_shadow
from trafficverse.api.models import ExternalLocalStepRequest, VehicleControlRequest
from trafficverse.cli import main
from trafficverse.domain.enums import AutomationLevel, VehicleAction
from trafficverse.domain.models.common import Vector3
from trafficverse.domain.models.observation import (
    DrivingContext,
    LocalObservationFrame,
    VehicleObservation,
)
from trafficverse.domain.models.vehicle import VehicleRoadContext, VehicleState

ROOT = Path(__file__).resolve().parents[3]
RULES = ROOT / "configs/headless.rules.yaml"


def _step(
    index: int,
    *,
    vehicle_id: str = "ego",
    experiment: int = 1,
    speed_request: float | None = None,
    acceleration_request: float | None = None,
    legacy: bool = False,
) -> str:
    experiment_id = UUID(int=experiment)
    vehicle = VehicleState(
        experiment_id=experiment_id,
        vehicle_id=vehicle_id,
        simulation_time_ms=index * 50,
        sequence=index + int(legacy),
        automation_level=AutomationLevel.HUMAN,
        position=Vector3(x=0.0, y=0.0),
        speed_mps=float(index),
        acceleration_mps2=0.0,
        heading_rad=0.0,
        lane_id="road_0",
        controller_id="sumo",
        action=VehicleAction.KEEP_LANE,
        risk_score=0.0,
    )
    observation = VehicleObservation(
        ego=vehicle,
        radius_m=100.0,
        driving_context=DrivingContext(road=VehicleRoadContext(lane_speed_limit_mps=22.0)),
    )
    frame = LocalObservationFrame(
        experiment_id=experiment_id,
        sequence=index,
        simulation_time_ms=index * 50,
        radius_m=100.0,
        observations=(observation,),
    )
    controls: tuple[VehicleControlRequest, ...] = ()
    if speed_request is not None or acceleration_request is not None:
        controls = (
            VehicleControlRequest(
                vehicle_id=vehicle_id,
                desired_speed_mps=speed_request,
                desired_acceleration_mps2=acceleration_request,
            ),
        )
    request = ExternalLocalStepRequest(
        expected_sequence=index - 1, radius_m=100, actions=controls, all_vehicles=True
    )
    return json.dumps(
        {"request": request.model_dump(mode="json"), "response": frame.model_dump(mode="json")}
    )


def _trace(root: Path, lines: list[str]) -> Path:
    path = root / "steps.jsonl"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def _config(root: Path, wrapper: str) -> Path:
    config = root / "agent.yaml"
    config.write_text(
        yaml.safe_dump(
            {
                "map_id": "unused",
                "bindings": [
                    {
                        "name": "shadow",
                        "wrapper": f"{__name__}:{wrapper}",
                        "vehicle_ids": ["ego"],
                        "decision_interval_ms": 1000,
                        "memory": {"enabled": True, "max_steps": 1},
                        "skills": ["human_normal"],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return config


def _rows(directory: Path) -> list[dict[str, str]]:
    with (directory / "comparisons.csv").open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


class HistoricalInput:
    def decide(
        self, observations: tuple[VehicleObservation, ...]
    ) -> tuple[VehicleControlRequest, ...]:
        raise AssertionError("This agent needs recorded memory and a skill")

    def decide_with_context(
        self, inputs: tuple[AgentInput, ...]
    ) -> tuple[VehicleControlRequest, ...]:
        (item,) = inputs
        assert item.skills[0].content
        assert item.memory is not None and item.observation.radius_m == 100
        speed = 100.0
        if item.memory:
            (previous,) = item.memory
            assert previous.requested_action is not None
            assert previous.requested_action.desired_speed_mps is not None
            assert previous.next_state is not None
            assert previous.next_state.speed_mps == item.observation.ego.speed_mps
            speed = previous.requested_action.desired_speed_mps + 1
        return (VehicleControlRequest(vehicle_id="ego", desired_speed_mps=speed),)


class InvalidAgent:
    def decide(
        self, observations: tuple[VehicleObservation, ...]
    ) -> tuple[VehicleControlRequest, ...]:
        if observations[0].ego.sequence == 1:
            raise RuntimeError("PRIVATE_PROVIDER_DETAIL")
        if observations[0].ego.sequence == 2:
            return (VehicleControlRequest(vehicle_id="not-assigned", desired_speed_mps=10.0),)
        if observations[0].ego.sequence == 3:
            return (VehicleControlRequest(vehicle_id="ego", desired_speed_mps=float("inf")),)
        return ()


def test_comparison_aligns_previous_observation_to_next_request_and_ignores_initial_step(
    tmp_path: Path,
) -> None:
    trace = _trace(
        tmp_path,
        [
            _step(1, legacy=True),
            _step(2, acceleration_request=1.9, legacy=True),
            _step(3, acceleration_request=-2.1, legacy=True),
            _step(4, legacy=True),
        ],
    )
    original = trace.read_bytes()
    assert run_shadow(trace=trace, agent_config=RULES, output=tmp_path / "out") == 0
    folder = next((tmp_path / "out").iterdir())
    report = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
    assert report["from_ms"] == report["trace"]["warmup_frames"] == 0
    assert report["frames"] == 3 and report["observations"] == 3
    assert report["recorded_actions"] == 2 and report["shadow_actions"] == 3
    assert report["identical"] == 1 and report["changed"] == 2
    assert report["largest_acceleration_deltas"][0]["sequence"] == 2
    assert report["largest_acceleration_deltas"][0]["acceleration_delta_mps2"] == 4.0
    assert report["largest_speed_deltas"] == []
    assert trace.read_bytes() == original
    assert [int(r["sequence"]) for r in _rows(folder)] == [1, 2, 3]
    assert "未执行" in (folder / "report.html").read_text(encoding="utf-8")
    assert "never executed" in (folder / "report.en.html").read_text(encoding="utf-8")


def test_stride_replays_actual_actions_including_skipped_frames_and_honors_limit(
    tmp_path: Path,
) -> None:
    trace = _trace(tmp_path, [_step(i, speed_request=float(i)) for i in range(1, 9)])
    config = _config(tmp_path, "HistoricalInput")
    run_shadow(trace=trace, agent_config=config, stride=2, limit=2, output=tmp_path / "out")
    folder = next((tmp_path / "out").iterdir())
    rows = _rows(folder)
    assert [r["sequence"] for r in rows] == ["1", "3"]
    assert [float(r["shadow_speed_mps"]) for r in rows] == [100.0, 4.0]
    report = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
    assert report["stop_reason"] == "limit" and report["trace"]["lines"] == 4
    assert report["failed_frames"] == 0


def test_from_ms_starts_stride_and_empty_memory_at_the_inclusive_input_time(
    tmp_path: Path,
) -> None:
    trace = _trace(tmp_path, [_step(i, speed_request=float(i)) for i in range(1, 9)])
    run_shadow(
        trace=trace,
        agent_config=_config(tmp_path, "HistoricalInput"),
        from_ms=100,
        stride=2,
        limit=2,
        output=tmp_path / "out",
    )
    folder = next((tmp_path / "out").iterdir())
    rows = _rows(folder)
    assert [row["simulation_time_ms"] for row in rows] == ["100", "200"]
    # No history from 50 ms. The in-window, stride-skipped 150 ms request is remembered.
    assert [float(row["shadow_speed_mps"]) for row in rows] == [100.0, 5.0]
    report = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
    assert report["from_ms"] == 100
    assert report["trace"]["warmup_frames"] == 1
    assert report["trace"]["lines"] == 5 and report["trace"]["transitions"] == 4
    assert report["trace"]["eligible_frames"] == 3
    assert report["stop_reason"] == "limit" and report["failed_frames"] == 0
    assert "输入时间 ≥ 100 ms" in (folder / "report.html").read_text(encoding="utf-8")
    assert "Input time ≥ 100 ms" in (folder / "report.en.html").read_text(encoding="utf-8")


def test_cli_from_ms_keeps_later_frames_without_a_recorded_request(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    trace = _trace(tmp_path, [_step(1), _step(2), _step(3, acceleration_request=1.9), _step(4)])
    args = [
        "shadow",
        "--trace",
        str(trace),
        "--agent-config",
        str(RULES),
        "--from-ms",
        "100",
        "--output",
        str(tmp_path / "out"),
    ]
    assert main(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["from_ms"] == 100
    rows = _rows(Path(result["output"]))
    assert [row["sequence"] for row in rows] == ["2", "3"]
    assert rows[-1]["change"] == "shadow_only"


def test_warmup_validates_trace_and_preserves_experiment_identity_before_sampling(
    tmp_path: Path,
) -> None:
    trace = _trace(
        tmp_path, [_step(1), "{broken", _step(2, experiment=999), _step(3), _step(4), _step(5)]
    )
    run_shadow(trace=trace, agent_config=RULES, output=tmp_path / "out", from_ms=151)
    folder = next((tmp_path / "out").iterdir())
    assert [row["sequence"] for row in _rows(folder)] == ["4"]
    stats = json.loads((folder / "summary.json").read_text(encoding="utf-8"))["trace"]
    assert stats["experiment_id"] == str(UUID(int=1))
    assert stats["invalid_lines"] == 2 and stats["unpaired_requests"] == 1
    assert stats["transitions"] == 2 and stats["warmup_frames"] == 1


def test_warmup_only_prefix_never_loads_wrapper_or_publishes_empty_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(shadow, "load_agent", lambda *_: pytest.fail("No agent should run"))
    trace = _trace(tmp_path, [_step(1), _step(2), _step(3)])
    # The last response reaches 150 ms, but its decision has no recorded next request.
    with pytest.raises(ValueError, match="matching.*150 ms"):
        run_shadow(
            trace=trace,
            agent_config=_config(tmp_path, "HistoricalInput"),
            output=tmp_path / "out",
            from_ms=150,
        )
    assert not list((tmp_path / "out").iterdir())


@pytest.mark.parametrize("from_ms", [-1, True, 0.5])
def test_invalid_from_ms_is_rejected_before_io(tmp_path: Path, from_ms: int) -> None:
    with pytest.raises(ValueError, match="from-ms"):
        run_shadow(trace=tmp_path / "missing", agent_config=RULES, output=tmp_path, from_ms=from_ms)


def test_broken_lines_and_experiment_changes_break_alignment_and_clear_memory(
    tmp_path: Path,
) -> None:
    trace = _trace(
        tmp_path,
        [
            _step(1),
            _step(2, speed_request=8.5),
            "{broken",
            _step(3),
            _step(4, speed_request=9.0),
            _step(5, experiment=999),
            _step(7),
            _step(8),
            '{"request":',
        ],
    )
    run_shadow(
        trace=trace, agent_config=_config(tmp_path, "HistoricalInput"), output=tmp_path / "out"
    )
    folder = next((tmp_path / "out").iterdir())
    rows = _rows(folder)
    assert [r["sequence"] for r in rows] == ["1", "3", "7"]
    assert [float(r["shadow_speed_mps"]) for r in rows] == [100.0, 100.0, 100.0]
    report = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
    assert report["trace"]["invalid_lines"] == 3


def test_invalid_agent_responses_fall_back_without_leaking_input_or_errors(tmp_path: Path) -> None:
    trace = _trace(tmp_path, [_step(i) for i in range(1, 6)])
    run_shadow(trace=trace, agent_config=_config(tmp_path, "InvalidAgent"), output=tmp_path / "out")
    folder = next((tmp_path / "out").iterdir())
    report = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
    assert report["failed_frames"] == 3 and report["fallback_count"] == 4
    assert report["shadow_coverage"] == 0 and report["shadow_actions"] == 0
    for path in folder.iterdir():
        output = path.read_text(encoding="utf-8")
        assert "PRIVATE_PROVIDER_DETAIL" not in output and "road_0" not in output


def test_explicit_vehicle_overrides_config_and_escapes_spreadsheet_and_html_data(
    tmp_path: Path,
) -> None:
    vehicle = "=A1+<img src=x>"
    trace = _trace(tmp_path, [_step(i, vehicle_id=vehicle) for i in (1, 2)])
    run_shadow(trace=trace, agent_config=RULES, vehicle=vehicle, output=tmp_path / "out")
    folder = next((tmp_path / "out").iterdir())
    assert _rows(folder)[0]["vehicle_id"] == "'" + vehicle
    text = (folder / "report.html").read_text(encoding="utf-8")
    assert "<img src=x>" not in text and "&lt;img" in text
    with pytest.raises(ValueError, match="matching"):
        run_shadow(trace=trace, agent_config=RULES, output=tmp_path / "out")
    assert len(list((tmp_path / "out").iterdir())) == 1


@pytest.mark.parametrize(("stride", "limit"), [(0, 1), (1, 0), (1, 10001)])
def test_bad_shadow_arguments_are_rejected_before_loading_a_model(
    tmp_path: Path, stride: int, limit: int
) -> None:
    with pytest.raises(ValueError, match="stride|limit"):
        run_shadow(
            trace=tmp_path / "missing",
            agent_config=RULES,
            stride=stride,
            limit=limit,
            output=tmp_path,
        )


def test_oversized_input_and_row_limit_never_process_a_partial_frame(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = yaml.safe_load(RULES.read_text(encoding="utf-8"))
    config["bindings"][0].update(vehicle_ids=[], all_vehicles=True)
    path = tmp_path / "all.yaml"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    lines = ["!" * 9600]
    for index in range(1, 5):
        step = json.loads(_step(index, acceleration_request=1.9))
        second = json.loads(_step(index, vehicle_id="car-b"))
        step["response"]["observations"].extend(second["response"]["observations"])
        if index == 2:
            step["response"]["events"] = [
                {
                    "event_id": str(UUID(int=2)),
                    "experiment_id": str(UUID(int=1)),
                    "event_type": "vehicle.control.rejected",
                    "severity": "WARNING",
                    "simulation_time_ms": 100,
                    "payload": {"vehicle_id": "ego"},
                }
            ]
        lines.append(json.dumps(step))
    monkeypatch.setattr(shadow_trace, "_MAX_LINE_BYTES", 8000)
    monkeypatch.setattr(shadow, "_MAX_ROWS", 3)
    run_shadow(trace=_trace(tmp_path, lines), agent_config=path, output=tmp_path / "out")
    folder = next((tmp_path / "out").iterdir())
    report = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
    assert report["stop_reason"] == "row_limit"
    assert report["trace"]["oversized_lines"] == report["trace"]["invalid_lines"] == 1
    assert report["frames"] == 1 and report["observations"] == 2
    assert report["recorded_rejected"] == 1 and report["recorded_coverage"] == 0.5
    assert [row["vehicle_id"] for row in _rows(folder)] == ["ego", "car-b"]
    assert report["shadow_only"] == report["identical"] == 1


def test_bounded_chart_preserves_large_signed_difference_inside_a_bin(tmp_path: Path) -> None:
    trace = _trace(
        tmp_path, [_step(i, acceleration_request=95 if i == 30 else 0) for i in range(1, 323)]
    )
    run_shadow(trace=trace, agent_config=RULES, output=tmp_path / "out")
    folder = next((tmp_path / "out").iterdir())
    report = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
    assert len(report["difference_bins"]) <= 160
    peak = report["largest_acceleration_deltas"][0]
    assert peak["sequence"] == 29 and peak["acceleration_delta_mps2"] < -90
    bucket = next(
        b for b in report["difference_bins"] if b["start_sequence"] <= 29 <= b["end_sequence"]
    )
    assert bucket["acceleration_delta_mps2"] == peak["acceleration_delta_mps2"]
    assert bucket["speed_delta_mps"] is None
    for name in ("report.html", "report.en.html"):
        page = (folder / name).read_text(encoding="utf-8")
        assert "<svg" in page and "#29" in page and "<script" not in page


@pytest.mark.parametrize("count", [0, 2])
def test_unambiguous_single_binding_is_required(
    tmp_path: Path, count: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = yaml.safe_load(RULES.read_text(encoding="utf-8"))
    config["bindings"] *= count
    path = tmp_path / "invalid.yaml"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    monkeypatch.setattr(shadow, "load_agent", lambda *_: pytest.fail("No agent should run"))
    trace = _trace(tmp_path, [_step(1), _step(2)])
    with pytest.raises(ValueError, match="exactly one binding"):
        run_shadow(trace=trace, agent_config=path, output=tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_unpaired_missing_or_duplicate_frames_cannot_trigger_a_model_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(shadow, "load_agent", lambda *_: pytest.fail("No agent should run"))
    trace = _trace(tmp_path, [_step(1), _step(1), _step(3), _step(5), _step(4)])
    with pytest.raises(ValueError, match="matching"):
        run_shadow(trace=trace, agent_config=RULES, output=tmp_path / "out")
    assert not list((tmp_path / "out").iterdir())
