"""Compare requested actions and aggregate bounded, unit-specific disagreement lists."""

from __future__ import annotations

import csv
from collections import Counter
from math import ceil, isfinite
from typing import Literal, TextIO

from trafficverse.api.models import VehicleControlRequest
from trafficverse.domain.models.common import StrictModel

from .shadow_trace import TraceStats, Transition

StopReason = Literal["eof", "limit", "row_limit"]
Change = Literal["identical", "different", "recorded_only", "shadow_only", "both_defer"]
_TOP = 10


class Comparison(StrictModel):
    sequence: int
    simulation_time_ms: int
    vehicle_id: str
    change: Change
    recorded_rejected: bool
    shadow_failed: bool
    recorded_speed_mps: float | None
    shadow_speed_mps: float | None
    speed_delta_mps: float | None
    recorded_acceleration_mps2: float | None
    shadow_acceleration_mps2: float | None
    acceleration_delta_mps2: float | None
    recorded_lane_change: str | None
    shadow_lane_change: str | None
    recorded_stop: bool
    shadow_stop: bool


class FrameDifference(StrictModel):
    sequence: int
    simulation_time_ms: int
    changed: int
    observations: int
    example: Comparison


class ShadowTiming(StrictModel):
    mean: float
    p50: float
    p95: float
    maximum: float


class DifferenceBin(StrictModel):
    start_sequence: int
    end_sequence: int
    frames: int
    speed_delta_mps: float | None
    acceleration_delta_mps2: float | None


class ShadowReport(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    mode: Literal["proposals_only"] = "proposals_only"
    driver: str
    vehicle: str | None
    from_ms: int = 0
    stride: int
    limit: int
    stop_reason: StopReason
    trace: TraceStats
    frames: int
    observations: int
    recorded_actions: int
    recorded_rejected: int
    shadow_actions: int
    fallback_count: int
    failed_frames: int
    recorded_coverage: float
    shadow_coverage: float
    changed: int
    identical: int
    both_defer: int
    different: int
    recorded_only: int
    shadow_only: int
    timing_ms: ShadowTiming
    most_changed_frames: tuple[FrameDifference, ...]
    largest_speed_deltas: tuple[Comparison, ...]
    largest_acceleration_deltas: tuple[Comparison, ...]
    difference_bins: tuple[DifferenceBin, ...]


class Proposals(StrictModel):
    actions: tuple[VehicleControlRequest, ...] = ()
    failed: bool = False
    elapsed_ms: float


def _change(before: VehicleControlRequest | None, shadow: VehicleControlRequest | None) -> Change:
    if before is None:
        return "both_defer" if shadow is None else "shadow_only"
    if shadow is None:
        return "recorded_only"
    return "identical" if before == shadow else "different"


def _delta(left: float | None, right: float | None) -> float | None:
    if left is None or right is None or not isfinite(right - left):
        return None
    return right - left


def _stronger(first: float | None, second: float | None) -> float | None:
    if first is None or (second is not None and abs(second) > abs(first)):
        return second
    return first


def _compress(samples: list[tuple[int, float | None, float | None]]) -> tuple[DifferenceBin, ...]:
    """Keep the strongest signed difference in each of at most 160 sample windows."""
    size = ceil(len(samples) / 160)
    bins = []
    for offset in range(0, len(samples), size):
        window = samples[offset : offset + size]
        speed = acceleration = None
        for _, speed_delta, acceleration_delta in window:
            speed = _stronger(speed, speed_delta)
            acceleration = _stronger(acceleration, acceleration_delta)
        bins.append(
            DifferenceBin(
                start_sequence=window[0][0],
                end_sequence=window[-1][0],
                frames=len(window),
                speed_delta_mps=speed,
                acceleration_delta_mps2=acceleration,
            )
        )
    return tuple(bins)


def _compare(
    transition: Transition,
    vehicle_id: str,
    recorded: VehicleControlRequest | None,
    shadow: VehicleControlRequest | None,
    *,
    rejected: bool,
    failed: bool,
) -> Comparison:
    speed_a = recorded.desired_speed_mps if recorded else None
    speed_b = shadow.desired_speed_mps if shadow else None
    accel_a = recorded.desired_acceleration_mps2 if recorded else None
    accel_b = shadow.desired_acceleration_mps2 if shadow else None
    return Comparison(
        sequence=transition.before.sequence,
        simulation_time_ms=transition.before.simulation_time_ms,
        vehicle_id=vehicle_id,
        change=_change(recorded, shadow),
        recorded_rejected=rejected and recorded is not None,
        shadow_failed=failed,
        recorded_speed_mps=speed_a,
        shadow_speed_mps=speed_b,
        speed_delta_mps=_delta(speed_a, speed_b),
        recorded_acceleration_mps2=accel_a,
        shadow_acceleration_mps2=accel_b,
        acceleration_delta_mps2=_delta(accel_a, accel_b),
        recorded_lane_change=recorded.lane_change.value if recorded else None,
        shadow_lane_change=shadow.lane_change.value if shadow else None,
        recorded_stop=recorded.stop_requested if recorded else False,
        shadow_stop=shadow.stop_requested if shadow else False,
    )


def _rejections(transition: Transition) -> set[str]:
    return {
        str(event.payload.get("vehicle_id"))
        for event in transition.after.events
        if event.event_type == "vehicle.control.rejected" and isinstance(event.payload, dict)
    }


class ShadowMetrics:
    """Write all compared rows to CSV. Keep ten examples per ranking in memory."""

    def __init__(self, stream: TextIO) -> None:
        self._csv = csv.DictWriter(stream, fieldnames=[*Comparison.model_fields, "decision_ms"])
        self._csv.writeheader()
        self._counts: Counter[Change] = Counter()
        self._elapsed: list[float] = []
        self._samples: list[tuple[int, float | None, float | None]] = []
        self._most: list[FrameDifference] = []
        self._speed: list[Comparison] = []
        self._acceleration: list[Comparison] = []
        self._rejected = self._failed = 0
        self.observations = 0

    @property
    def frames(self) -> int:
        return len(self._elapsed)

    def _row(self, item: Comparison, elapsed_ms: float) -> None:
        self.observations += 1
        self._counts[item.change] += 1
        self._rejected += int(item.recorded_rejected)
        if item.speed_delta_mps:
            self._speed.append(item)
            self._speed.sort(key=lambda row: abs(row.speed_delta_mps or 0), reverse=True)
            del self._speed[_TOP:]
        if item.acceleration_delta_mps2:
            self._acceleration.append(item)
            self._acceleration.sort(
                key=lambda row: abs(row.acceleration_delta_mps2 or 0), reverse=True
            )
            del self._acceleration[_TOP:]
        values = item.model_dump()
        # Preserve numeric columns while neutralizing formulas in untrusted vehicle IDs.
        if item.vehicle_id.lstrip().startswith(("=", "+", "-", "@")):
            values["vehicle_id"] = "'" + item.vehicle_id
        self._csv.writerow({**values, "decision_ms": round(elapsed_ms, 4)})

    def add(self, transition: Transition, vehicles: tuple[str, ...], result: Proposals) -> None:
        self._elapsed.append(result.elapsed_ms)
        self._failed += int(result.failed)
        recorded = {action.vehicle_id: action for action in transition.recorded}
        proposed = {action.vehicle_id: action for action in result.actions}
        rejected = _rejections(transition)
        changes = 0
        example = None
        speed = acceleration = None
        for identifier in vehicles:
            row = _compare(
                transition,
                identifier,
                recorded.get(identifier),
                proposed.get(identifier),
                rejected=identifier in rejected,
                failed=result.failed,
            )
            self._row(row, result.elapsed_ms)
            speed = _stronger(speed, row.speed_delta_mps)
            acceleration = _stronger(acceleration, row.acceleration_delta_mps2)
            if row.change not in ("identical", "both_defer"):
                changes += 1
                example = example or row
        self._samples.append((transition.before.sequence, speed, acceleration))
        if example:
            self._most.append(
                FrameDifference(
                    sequence=example.sequence,
                    simulation_time_ms=example.simulation_time_ms,
                    changed=changes,
                    observations=len(vehicles),
                    example=example,
                )
            )
            self._most.sort(key=lambda f: (f.changed, f.changed / f.observations), reverse=True)
            del self._most[_TOP:]

    def summary(
        self,
        *,
        driver: str,
        vehicle: str | None,
        stride: int,
        limit: int,
        trace: TraceStats,
        stop_reason: StopReason,
        from_ms: int = 0,
    ) -> ShadowReport:
        if not self.observations:
            window = f" at or after {from_ms} ms" if from_ms else ""
            raise ValueError(
                f"No matching observations with an aligned next request in this trace{window}"
            )
        counts = self._counts
        recorded = self.observations - counts["both_defer"] - counts["shadow_only"]
        proposed = self.observations - counts["both_defer"] - counts["recorded_only"]
        timings = sorted(self._elapsed)
        return ShadowReport(
            driver=driver,
            vehicle=vehicle,
            from_ms=from_ms,
            stride=stride,
            limit=limit,
            trace=trace,
            stop_reason=stop_reason,
            frames=self.frames,
            observations=self.observations,
            recorded_actions=recorded,
            recorded_rejected=self._rejected,
            shadow_actions=proposed,
            fallback_count=self.observations - proposed,
            failed_frames=self._failed,
            recorded_coverage=recorded / self.observations,
            shadow_coverage=proposed / self.observations,
            changed=self.observations - counts["identical"] - counts["both_defer"],
            identical=counts["identical"],
            both_defer=counts["both_defer"],
            different=counts["different"],
            recorded_only=counts["recorded_only"],
            shadow_only=counts["shadow_only"],
            timing_ms=ShadowTiming(
                mean=sum(timings) / self.frames,
                p50=timings[ceil(self.frames * 0.5) - 1],
                p95=timings[ceil(self.frames * 0.95) - 1],
                maximum=timings[-1],
            ),
            most_changed_frames=tuple(self._most),
            largest_speed_deltas=tuple(self._speed),
            largest_acceleration_deltas=tuple(self._acceleration),
            difference_bins=_compress(self._samples),
        )
