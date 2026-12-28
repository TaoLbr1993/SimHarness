"""Exercise CI exit codes and portable replay links on a short, real HighwayEnv run."""

import csv
import json
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
import yaml

from trafficverse.cli import main
from trafficverse.domain.enums import ErrorCode
from trafficverse.domain.errors import TrafficVerseError
from trafficverse.domain.models.benchmark import BenchmarkSummary

pytestmark = [pytest.mark.integration, pytest.mark.traffic]


def _arguments(directory: Path, *, gap: float = 1.0, radius: float = 100.0) -> list[str]:
    path = directory / "plan.yaml"
    case = {
        "scene": "lab-signal",
        "engine": "highway",
        "drivers": ["native", "balanced"],
        "duration_ms": 1000,
        "branch_ms": 0,
        "decision_ms": 50,
        "radius_m": radius,
    }
    path.write_text(
        yaml.safe_dump(
            {
                "cases": [case],
                "limits": {"collisions": 0, "min_gap_m": gap},
                "max_regression": {"min_gap_m": 0.1},
            }
        ),
        encoding="utf-8",
    )
    return ["benchmark", "--config", str(path), "--output", str(directory), "--lang", "en"]


def test_real_benchmark_exports_and_exit_statuses(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = _arguments(tmp_path)
    with patch("trafficverse.benchmark_cli.load_lab_driver") as model:
        assert main(args) == 0
        model.assert_not_called()
    output = json.loads(capsys.readouterr().out)
    baseline = Path(output["summary"])
    case = BenchmarkSummary.model_validate_json(baseline.read_bytes()).cases[0]
    assert case.spec.engine == "highway"
    assert case.report_id is not None
    html = Path(output["html"]).read_text(encoding="utf-8")
    assert '<html lang="en">' in html and "{{summary}}" not in html
    assert '<script id="grids" type="application/json">[]</script>' in html
    assert "Ego collision (0/1)" in html and "主车碰撞 (0/1)" in html
    with (baseline.parent / "summary.csv").open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 2
    for row in rows:
        replay = Path(row["replay"])
        assert not replay.is_absolute()
        assert (baseline.parent / replay).is_file()
        assert (baseline.parent / replay.with_suffix(".json")).is_file()
    with (baseline.parent / "checks.csv").open(encoding="utf-8-sig", newline="") as stream:
        assert len(list(csv.DictReader(stream))) == 4
    args.extend(["--baseline", str(baseline)])
    assert main(args) == 0
    comparison = Path(json.loads(capsys.readouterr().out)["summary"])
    checks = (
        BenchmarkSummary.model_validate_json(comparison.read_bytes()).cases[0].drivers[0].checks
    )
    assert len(checks) == 3 and checks[-1].scope == "baseline"
    assert checks[-1].reference == checks[-1].actual
    assert main(_arguments(tmp_path, gap=1000)) == 1
    assert main([*_arguments(tmp_path, radius=75), "--baseline", str(baseline)]) == 3


def test_sensing_export_maps_each_cell_to_a_real_case_and_keeps_holes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = _arguments(tmp_path)
    path = tmp_path / "plan.yaml"
    plan = yaml.safe_load(path.read_text(encoding="utf-8"))
    plan["cases"] = [
        {**plan["cases"][0], "radius_m": radius, "decision_ms": interval}
        for radius, interval in ((100, 50), (15, 50), (15, 200))
    ]
    path.write_text(yaml.safe_dump(plan), encoding="utf-8")
    assert main(args) == 0
    output = json.loads(capsys.readouterr().out)
    html = Path(output["html"]).read_text(encoding="utf-8")
    assert "{{sensing_" not in html
    payload = html.split('<script id="grids" type="application/json">')[1].split("</script>")[0]
    balanced, native = json.loads(payload)
    assert balanced["driver"] == "balanced"
    assert balanced["indices"] == native["indices"] == [[1, 2], [0, None]]
    summary = Path(output["summary"])
    cases = BenchmarkSummary.model_validate_json(summary.read_bytes()).cases
    for r, indices in zip(balanced["radii"], balanced["indices"], strict=True):
        for period, index in zip(balanced["intervals"], indices, strict=True):
            if index is None:
                continue
            case = cases[index]
            assert (case.spec.radius_m, case.spec.decision_ms) == (r, period)
            assert (summary.parent / "reports" / str(case.report_id) / "report.html").is_file()


def test_engine_failure_is_recorded_without_leaking_details(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    failure = TrafficVerseError(ErrorCode.COMPONENT_UNAVAILABLE, "private provider message")
    with patch("trafficverse.benchmark_cli.compare", side_effect=failure):
        assert main(_arguments(tmp_path)) == 2
    captured = capsys.readouterr()
    output = json.loads(captured.out)
    report = Path(output["summary"]).read_text(encoding="utf-8")
    assert "private provider message" not in report + captured.out + captured.err
    summary = BenchmarkSummary.model_validate_json(report)
    assert summary.status == "error"
    assert summary.cases[0].error_code == ErrorCode.COMPONENT_UNAVAILABLE.value
    assert summary.cases[0].report_id is None


def test_wrong_baseline_file_fails_before_simulation(tmp_path: Path) -> None:
    args = _arguments(tmp_path)
    with (
        patch("trafficverse.benchmark_cli.compare") as compare,
        pytest.raises(SystemExit) as caught,
    ):
        main([*args, "--baseline", str(tmp_path / "plan.yaml")])
    assert caught.value.code == 2
    compare.assert_not_called()


def test_agent_with_only_fallback_actions_is_inconclusive(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    agent = Mock()
    agent.decide.return_value = None
    with patch("trafficverse.benchmark_cli.load_lab_driver", return_value=agent):
        assert main([*_arguments(tmp_path), "--agent-config", "fake-agent.yaml"]) == 3
    assert agent.decide.called
    output = json.loads(capsys.readouterr().out)
    summary = BenchmarkSummary.model_validate_json(Path(output["summary"]).read_bytes())
    row = summary.cases[0].drivers[-1]
    assert row.driver == "agent"
    assert row.status == "incomparable"
    assert {check.reason for check in row.checks} == {"no_agent_controls"}
