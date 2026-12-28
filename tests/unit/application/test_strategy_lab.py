"""Regression checks for the comparison clock, control replay, measurements and cleanup."""

from __future__ import annotations

import asyncio
import json
import shutil
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import Event
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from trafficverse.adapters.persistence.lab_store import FileLabStore, lab_directory
from trafficverse.agent_harness.shadow_trace import TraceStats, transitions
from trafficverse.api.lab_page import LabPage
from trafficverse.application.lab_experiment import branch_source, compare
from trafficverse.application.lab_service import StrategyLab
from trafficverse.application.lab_telemetry import summarize
from trafficverse.cli import main
from trafficverse.domain.enums import AutomationLevel, ErrorCode, VehicleAction
from trafficverse.domain.errors import TrafficVerseError
from trafficverse.domain.models.common import Vector3
from trafficverse.domain.models.observation import LocalObservationFrame
from trafficverse.domain.models.simulation import SimulationFrame, TrafficSnapshot
from trafficverse.domain.models.strategy_lab import (
    BrakePulse,
    LabOrigin,
    LabReport,
    LabSpec,
)
from trafficverse.domain.models.vehicle import ControlCommand, VehicleRoadContext, VehicleState
from trafficverse.lab_cli import run_lab
from trafficverse.ports.strategy_lab import LabStepPort

ROOT = Path(__file__).resolve().parents[3]
SPEC = LabSpec(
    scene="lab-brake-wave",
    engine="sumo",
    duration_ms=1000,
    branch_ms=200,
    decision_ms=150,
    radius_m=10.0,
    drivers=("native", "balanced"),
    pulse=BrakePulse(start_ms=250, end_ms=400, speed_mps=3),
)


class _Simulation:
    """A fixed microscopic fixture. Timestamp and real 50 ms control window are enforced."""

    step_ms = 50

    def __init__(self, experiment_id: UUID, drift: int = 0) -> None:
        self.experiment_id = experiment_id
        self.commands: list[Mapping[str, ControlCommand]] = []
        self.drift = drift

    async def step_external(
        self, expected_sequence: int, commands: Mapping[str, ControlCommand]
    ) -> SimulationFrame:
        assert len(self.commands) == expected_sequence
        self.commands.append(commands)
        sequence = len(self.commands)
        speed = 10.0 if "ego" not in commands else 9.0
        vehicles = tuple(
            VehicleState(
                experiment_id=self.experiment_id,
                vehicle_id=key,
                sequence=sequence,
                simulation_time_ms=50 * sequence,
                automation_level=AutomationLevel.HUMAN,
                position=Vector3(x=x, y=0),
                speed_mps=speed if key == "ego" else 0,
                acceleration_mps2=-3 if sequence in (2, 3, 7, 8, 9) else 0,
                heading_rad=0,
                lane_id="lane_0",
                controller_id="test",
                action=VehicleAction.KEEP_LANE,
                risk_score=0,
            )
            for key, x in (("ego", self.drift), ("lead", 15))
        )
        return SimulationFrame(
            traffic=TrafficSnapshot(
                experiment_id=self.experiment_id,
                sequence=sequence,
                simulation_time_ms=sequence * 50,
                vehicles=vehicles,
                collision_vehicle_ids=("ego",) if 5 <= sequence <= 7 else (),
                vehicle_road_context={
                    v.vehicle_id: VehicleRoadContext(
                        lane_speed_limit_mps=20,
                        lane_center_position_m=v.position.x,
                        vehicle_length_m=5,
                    )
                    for v in vehicles
                },
            )
        )


class _Factory:
    def __init__(self, *, block: bool = False, drift: bool = False, failure: bool = False) -> None:
        self.engines: list[_Simulation] = []
        self.closed = 0
        self.entered, self.release = Event(), Event()
        self.block, self.drift, self.failure = block, drift, failure

    def network(self, spec: LabSpec) -> dict[str, object]:
        return {"features": [], "description": "</script><script>unexpected()</script>"}

    @asynccontextmanager
    async def open(self, spec: LabSpec, experiment_id: UUID) -> AsyncIterator[LabStepPort]:
        engine = _Simulation(experiment_id, int(self.drift and bool(self.engines)))
        self.engines.append(engine)
        self.entered.set()
        try:
            if self.block:
                assert self.release.wait(timeout=5)
            if self.failure:
                raise RuntimeError("private engine error")
            yield engine
        finally:
            self.closed += 1


def _run(factory: _Factory, spec: LabSpec = SPEC, parent: LabReport | None = None) -> LabReport:
    return asyncio.run(
        compare(
            factory,
            spec,
            uuid4(),
            datetime.now(timezone.utc),
            lambda _, __: None,
            parent=parent,
        )
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"drivers": ["balanced", "eco"]},
        {"drivers": ["native", "native"]},
        {"drivers": ["native", "yield_merge"]},
        {"drivers": ["native", "not-installed"]},
        {"duration_ms": 90000},
        {"decision_ms": 0},
        {"decision_ms": 75},
        {"radius_m": float("inf")},
        {"branch_ms": 950},
        {"branch_ms": 0, "origin": {"driver": "native", "report_id": str(uuid4())}},
        {"pulse": {"start_ms": 600, "end_ms": 600, "speed_mps": 3}},
        {"pulse": {"start_ms": 600, "end_ms": 1100, "speed_mps": 3}},
        {"scene": "../../not-a-map"},
        {"api_key": "never accepted"},
    ],
)
def test_bad_settings_rejected_before_start(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        LabSpec.model_validate({**SPEC.model_dump(), **changes})


def test_cli_selects_policy_order_with_an_implicit_native_reference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    factory = _Factory()
    monkeypatch.setattr("trafficverse.lab_cli.LabRuntime", lambda *_: factory)
    config = tmp_path / "input.yaml"
    config.write_text(SPEC.model_dump_json(), encoding="utf-8")
    args = ["lab", "--config", str(config), "--output", str(tmp_path), "--scenario", "lab-merge"]
    assert main([*args, "--drivers", "merge_assist", "idm", "smooth"]) == 0
    result = json.loads(capsys.readouterr().out)
    report = LabReport.model_validate_json(Path(result["html"]).with_suffix(".json").read_bytes())
    assert report.spec.drivers == ("native", "merge_assist", "idm", "smooth")
    assert report.spec.scene == "lab-merge" and report.spec.pulse is None
    assert len(factory.engines) == 4
    for roster in (
        ["idm", "idm"],
        ["native", "agent"],
        ["unknown"],
        ["native"],
        ["balanced", "eco", "swift", "queue", "smooth", "preview"],
    ):
        with pytest.raises(SystemExit) as failure:
            main([*args, "--drivers", *roster])
        assert failure.value.code == 2
    assert len(factory.engines) == 4


def test_optional_lab_traces_preserve_the_real_observation_action_pairs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    factory = _Factory()
    monkeypatch.setattr("trafficverse.lab_cli.LabRuntime", lambda *_: factory)
    config = tmp_path / "input.yaml"
    config.write_text(SPEC.model_dump_json(), encoding="utf-8")
    output = tmp_path / "reports"
    args = (ROOT, config, None, output, "zh", None, None)
    assert run_lab(*args, record_steps=True) == 0
    result = json.loads(capsys.readouterr().out)
    assert Path(result["html"]).is_file()
    assert set(result["steps"]) == {"native", "balanced"}
    for driver, path in result["steps"].items():
        counts = TraceStats()
        pairs = list(transitions(Path(path), counts))
        assert counts.invalid_lines == counts.unpaired_requests == 0
        assert counts.lines == 20 and len(pairs) == 19
        assert pairs[3].before.simulation_time_ms == SPEC.branch_ms
        assert pairs[3].before.radius_m == SPEC.radius_m
        assert pairs[3].before.observations[0].nearby_vehicles == ()
        commands = factory.engines[int(driver == "balanced")].commands
        for pair in pairs:
            batch = commands[pair.before.sequence]
            assert tuple(action.vehicle_id for action in pair.recorded) == tuple(batch)
            for action in pair.recorded:
                cmd = batch[action.vehicle_id]
                assert action.desired_speed_mps == cmd.desired_speed_mps
                assert action.desired_acceleration_mps2 == cmd.desired_acceleration_mps2

    assert run_lab(*args) == 0
    result = json.loads(capsys.readouterr().out)
    assert not result["steps"] and not (Path(result["html"]).parent / "steps").exists()
    before = set(output.iterdir())
    factory.failure = True
    with pytest.raises(RuntimeError, match="private engine error"):
        run_lab(*args, record_steps=True)
    assert set(output.iterdir()) == before


def test_authoritative_clock_scheduling_pulse_release_and_independent_safety_measurements() -> None:
    factory = _Factory()
    result = _run(factory)
    assert result.prefix_matches and factory.closed == 2
    assert len({ep.experiment_id for ep in result.episodes}) == 2
    native, policy = result.episodes
    assert [
        i * 50 for i, commands in enumerate(factory.engines[0].commands) if "lead" in commands
    ] == [250, 300, 350]
    assert not any("ego" in commands for commands in factory.engines[0].commands)
    assert [
        s.decision.observed_ms for s in policy.samples if s.decision.acceleration_mps2 is not None
    ] == [200, 350, 500, 650, 800, 950]
    assert policy.samples[4].decision.reason == "accelerate"
    assert policy.samples[5].decision.reason == "waiting"
    assert policy.samples[4].decision.leader_id is None
    assert policy.samples[4].observed_ids == ()
    assert policy.samples[4].leader_id == "lead"
    assert native.metrics.min_gap_m == 10 and native.metrics.min_ttc_s == 1
    assert native.metrics.risk_ms == 1000
    assert native.metrics.hard_brakes == 2 and native.metrics.collisions == 1
    assert native.metrics.distance_m == 10 and native.metrics.mean_speed_mps == 10
    assert policy.metrics.distance_m == pytest.approx(9.7)
    assert policy.metrics.decisions == policy.metrics.controls == 6
    assert sum(e.kind == "collision" for e in policy.events) == 1
    assert [s.time_ms for s in policy.samples if s.collision] == [250]
    assert [e.time_ms for e in policy.events if e.kind.startswith("pulse")] == [250, 400]
    assert result.differences[0].time_ms == 250 and result.differences[0].delta_mps == -1
    assert result.reference is None
    assert [s.time_ms for s in policy.samples if s.opposite_acceleration] == [400]
    assert [e.time_ms for e in policy.events if e.kind == "opposite_acceleration"] == [400]
    assert not any(s.opposite_acceleration for s in native.samples)


def test_jerk_counts_only_adjacent_measurements_after_handoff() -> None:
    episode = _run(_Factory()).episodes[0]
    # Of the 16 post-handoff frames, just two adjacent pairs change by 3 m/s².
    assert episode.metrics.rms_jerk_mps3 == pytest.approx((2 * 60**2 / 15) ** 0.5)
    samples = episode.samples
    with_hole = (
        samples[4],
        samples[5].model_copy(update={"acceleration_mps2": None}),
        samples[6],
    )
    result = summarize(SPEC, "native", uuid4(), with_hole, 50)
    assert result.metrics.rms_jerk_mps3 is None
    gap = summarize(SPEC, "native", uuid4(), (samples[4], samples[6]), 50)
    assert gap.metrics.rms_jerk_mps3 is None
    constant = summarize(SPEC, "native", uuid4(), samples[6:9], 50)
    assert constant.metrics.rms_jerk_mps3 == 0


def test_distinctive_decision_bookmark_excludes_replayed_and_rejected_requests() -> None:
    spec = SPEC.model_copy(update={"drivers": ("native", "smooth")})
    parent = _run(_Factory(), spec)
    policy = parent.episodes[1]
    assert [e.time_ms for e in policy.events if e.kind == "jerk_limit"] == [250]
    branch = spec.model_copy(
        update={
            "origin": LabOrigin(report_id=parent.report_id, driver="smooth"),
            "branch_ms": 500,
            "drivers": ("native", "balanced"),
        }
    )
    result = _run(_Factory(), branch, parent)
    for episode in result.episodes:
        assert episode.samples[4].decision.reason == "jerk_limit"
        assert not any(e.kind == "jerk_limit" for e in episode.events)
    sample = policy.samples[4]
    rejected = sample.model_copy(
        update={"decision": sample.decision.model_copy(update={"rejected": True})}
    )
    only = summarize(spec, "smooth", uuid4(), (rejected,), 50)
    assert all(e.kind != "jerk_limit" for e in only.events)


def test_branch_replays_selected_commands_then_changes_policy_and_checks_against_origin() -> None:
    factory = _Factory()
    parent = _run(factory)
    spec = SPEC.model_copy(
        update={
            "origin": LabOrigin(report_id=parent.report_id, driver="balanced"),
            "radius_m": 100,
            "decision_ms": 50,
            "branch_ms": 550,
        }
    )
    rerun = _run(factory, spec, parent)
    assert rerun.prefix_matches
    for engine in factory.engines[2:]:
        assert engine.commands[:11] == factory.engines[1].commands[:11]
    assert "ego" not in factory.engines[2].commands[11]
    assert "ego" in factory.engines[3].commands[11]
    assert rerun.episodes[1].samples[11].decision.leader_id == "lead"
    assert rerun.episodes[0].metrics.controls == rerun.episodes[0].metrics.decisions == 0
    assert rerun.episodes[0].samples[9].radius_m == 10
    assert rerun.episodes[0].samples[9].observed_ids == ()
    assert rerun.episodes[0].samples[10].radius_m == 100
    assert rerun.episodes[0].samples[10].observed_ids == ("lead",)
    edited = list(parent.episodes[1].samples)
    edited[10] = edited[10].model_copy(update={"gap_m": 50.0})
    altered = parent.model_copy(
        update={
            "episodes": (
                parent.episodes[0],
                parent.episodes[1].model_copy(update={"samples": tuple(edited)}),
            )
        }
    )
    assert not _run(_Factory(), spec, altered).prefix_matches
    assert not _run(_Factory(drift=True), spec, parent).prefix_matches
    with pytest.raises(TrafficVerseError, match="branch source"):
        branch_source(spec, None)
    with pytest.raises(TrafficVerseError, match="fork must preserve"):
        branch_source(spec.model_copy(update={"engine": "highway"}), parent)
    absent = LabOrigin(report_id=parent.report_id, driver="agent")
    with pytest.raises(TrafficVerseError, match="available episode"):
        branch_source(spec.model_copy(update={"origin": absent}), parent)


class _Agent:
    def __init__(self) -> None:
        self.calls = 0
        self.transitions = 0

    def decide(self, frame: LocalObservationFrame) -> ControlCommand | None:
        self.calls += 1
        assert frame.observations[0].ego.vehicle_id == "ego"
        assert not frame.observations[0].nearby_vehicles
        return None if self.calls % 2 else ControlCommand(stop_requested=True)

    def record_transition(
        self,
        before: LocalObservationFrame,
        command: ControlCommand | None,
        after: LocalObservationFrame,
    ) -> None:
        self.transitions += 1
        assert after.sequence == before.sequence + 1


def test_custom_driver_is_explicit_and_saved_branches_do_not_reinvoke_it() -> None:
    spec = SPEC.model_copy(update={"drivers": ("native", "agent")})
    factory = _Factory()
    with pytest.raises(ValueError, match="agent-config"):
        _run(factory, spec)
    assert not factory.engines
    agent = _Agent()
    report = asyncio.run(
        compare(factory, spec, uuid4(), datetime.now(timezone.utc), lambda *_: None, agent)
    )
    assert agent.calls == agent.transitions == 6
    assert report.episodes[1].metrics.controls == 3
    fork = SPEC.model_copy(
        update={
            "origin": LabOrigin(report_id=report.report_id, driver="agent"),
            "branch_ms": 800,
        }
    )
    rerun = _run(factory, fork, report)
    assert rerun.prefix_matches
    reference = rerun.reference
    assert reference is not None and reference.driver == "agent"
    assert reference.radius_m == report.spec.radius_m
    assert reference.metrics == report.episodes[1].metrics
    assert [s.speed_mps for s in reference.samples] == [
        s.speed_mps for s in report.episodes[1].samples
    ]
    assert "reference" not in reference.model_dump()
    assert factory.engines[2].commands[:16] == factory.engines[1].commands[:16]
    assert agent.calls == 6


@pytest.mark.parametrize("winerror, attempts", [(32, 2), (145, 2), (87, 1)])
def test_lab_directory_only_retries_transient_windows_locks(
    winerror: int, attempts: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "arm"
    root.mkdir()
    (root / "frame.xml").write_text("data", encoding="utf-8")
    remove = shutil.rmtree
    calls = 0

    def remove_locked(path: Path) -> None:
        nonlocal calls
        assert path == root.resolve()
        calls += 1
        if calls == 1:
            error = PermissionError("test lock")
            error.winerror = winerror
            raise error
        remove(path)

    monkeypatch.setattr(
        "trafficverse.adapters.persistence.lab_store.mkdtemp", lambda **_: str(root)
    )
    monkeypatch.setattr("trafficverse.adapters.persistence.lab_store.shutil.rmtree", remove_locked)

    async def exercise() -> None:
        async with lab_directory() as directory:
            assert directory == root.resolve()

    if attempts == 1:
        with pytest.raises(PermissionError):
            asyncio.run(exercise())
        assert root.exists()
    else:
        asyncio.run(exercise())
        assert not root.exists()
    assert calls == attempts


def test_file_round_trip_and_html_escapes_embedded_data(tmp_path: Path) -> None:
    store = FileLabStore(tmp_path)
    report = _run(_Factory())
    store.save(report)
    directory = tmp_path / str(report.report_id)
    assert store.report(report.report_id) == report
    page = LabPage(ROOT / "ui/web/lab")
    html = page.render(SPEC, report, "en")
    assert '<html lang="en">' in html and "{{report}}" not in html
    assert "</script><script>unexpected()" not in html
    assert r"\u003c/script>" in html
    assert str(report.report_id) in html
    assert str(report.report_id) not in page.render(SPEC, None, "zh")
    broken = tmp_path / str(uuid4())
    broken.mkdir()
    (broken / "summary.json").write_text("bad", encoding="utf-8")
    assert store.recent(5) == (store.job(report.report_id),)
    (directory / "report.json").write_text(
        report.model_copy(update={"report_id": uuid4()}).model_dump_json(), encoding="utf-8"
    )
    with pytest.raises(TrafficVerseError):
        store.report(report.report_id)
    (directory / "summary.json").write_text("{", encoding="utf-8")
    assert store.recent(5) == ()


def test_single_slot_cancel_recovery_failure_and_shutdown(tmp_path: Path) -> None:
    async def run() -> None:
        factory = _Factory(block=True)
        service = StrategyLab(SPEC, factory, FileLabStore(tmp_path), LabPage(ROOT / "ui/web/lab"))

        async def terminal(identifier: UUID) -> str:
            while True:
                job = await service.get(identifier)
                if job.state in {"completed", "failed", "cancelled"}:
                    return job.state
                await asyncio.sleep(0.01)

        with pytest.raises(TrafficVerseError) as error:
            await service.start(SPEC.model_copy(update={"drivers": ("native", "agent")}))
        assert error.value.code == ErrorCode.SCENARIO_VALIDATION_FAILED
        first = await service.start(SPEC)
        assert await asyncio.to_thread(factory.entered.wait, 3)
        with pytest.raises(TrafficVerseError) as conflict:
            await service.start(SPEC)
        assert conflict.value.code == ErrorCode.RESOURCE_CONFLICT
        assert (await service.cancel(first.report_id)).state == "cancelling"
        factory.release.set()
        assert await terminal(first.report_id) == "cancelled"
        assert (await service.cancel(first.report_id)).state == "cancelled"
        assert not (await service.index(5)).recent and factory.closed == 1
        factory.failure = True
        failed = await service.start(SPEC)
        assert await terminal(failed.report_id) == "failed"
        assert factory.closed == 2
        assert "private engine" not in (await service.get(failed.report_id)).model_dump_json()
        factory.failure = False
        last = await service.start(SPEC)
        assert await terminal(last.report_id) == "completed"
        report = await service.report(last.report_id)
        assert report.prefix_matches
        live = await service.get(last.report_id)
        assert live.completed_metrics == {ep.driver: ep.metrics for ep in report.episodes}
        assert (await service.index(5)).recent[0] == live
        assert len((await service.index(5)).recent) == 1
        await service.close()
        await service.close()
        with pytest.raises(TrafficVerseError):
            await service.start(SPEC)

    asyncio.run(asyncio.wait_for(run(), timeout=8))
