"""Locate sustained motion episodes in one pass over sparse replay deltas."""

from __future__ import annotations

import asyncio
from collections import Counter
from dataclasses import dataclass
from math import ceil

from trafficverse.domain.models.replay_moments import (
    MomentKind,
    MomentQuery,
    Motion,
    MotionDelta,
    MotionTrace,
    ReplayMoment,
    ReplayMoments,
)
from trafficverse.ports.replay_moments import ReplayMomentPort


@dataclass(slots=True)
class _Episode:
    start_ms: int
    anchor_ms: int
    sequence: int
    motion: Motion


def _rank(item: ReplayMoment) -> tuple[float, int, str]:
    # More negative acceleration first, longest stops first, earliest collisions first.
    weight = 0.0
    if item.kind == "brake":
        weight = item.acceleration_mps2 or 0
    elif item.kind == "stop":
        weight = item.start_ms - item.end_ms
    return weight, item.sequence, item.vehicle_id


class _Scan:
    """Track only open episodes, current vehicles and a bounded list per category."""

    def __init__(self, query: MomentQuery) -> None:
        self.query = query
        self.previous_ms = 0
        self.current: dict[str, Motion] = {}
        self.active: dict[tuple[MomentKind, str], _Episode] = {}
        self.counts: Counter[MomentKind] = Counter()
        self.best: dict[MomentKind, list[ReplayMoment]] = {
            "brake": [],
            "stop": [],
            "collision": [],
        }
        self.collided: set[str] = set()

    def _save(self, item: ReplayMoment) -> None:
        self.counts[item.kind] += 1
        ranking = self.best[item.kind]
        ranking.append(item)
        ranking.sort(key=_rank)
        del ranking[self.query.limit :]

    def _finish(self, key: tuple[MomentKind, str]) -> None:
        episode = self.active.pop(key, None)
        if episode is None:
            return
        kind, identifier = key
        threshold = self.query.brake_ms if kind == "brake" else self.query.stop_ms
        if self.previous_ms - episode.start_ms >= threshold:
            self._save(
                ReplayMoment(
                    kind=kind,
                    vehicle_id=identifier,
                    start_ms=episode.start_ms,
                    end_ms=self.previous_ms,
                    simulation_time_ms=episode.anchor_ms,
                    sequence=episode.sequence,
                    speed_mps=episode.motion.speed_mps,
                    acceleration_mps2=episode.motion.acceleration_mps2,
                )
            )

    def _update(
        self, kind: MomentKind, motion: Motion, qualifies: bool, frame: MotionDelta
    ) -> None:
        key = (kind, motion.vehicle_id)
        if not qualifies:
            self._finish(key)
            return
        episode = self.active.get(key)
        now = frame.simulation_time_ms
        if episode is None:
            self.active[key] = _Episode(now, now, frame.sequence, motion)
        elif kind == "brake" and motion.acceleration_mps2 < episode.motion.acceleration_mps2:
            episode.motion, episode.sequence, episode.anchor_ms = motion, frame.sequence, now

    def _close_all(self) -> None:
        for key in tuple(self.active):
            self._finish(key)

    def _apply(self, frame: MotionDelta) -> None:
        if frame.snapshot:
            self.current.clear()
        for identifier in frame.removed:
            self.current.pop(identifier, None)
            self._finish(("brake", identifier))
            self._finish(("stop", identifier))
        for motion in frame.changes:
            self.current[motion.vehicle_id] = motion
            braking = motion.acceleration_mps2 <= -self.query.brake_mps2
            self._update("brake", motion, braking, frame)
            self._update("stop", motion, motion.speed_mps <= self.query.stop_mps, frame)
        if frame.snapshot:
            # A snapshot omits vehicles that left, without explicit REMOVE rows.
            for key in tuple(self.active):
                if key[1] not in self.current:
                    self._finish(key)
        self.previous_ms = frame.simulation_time_ms
        for identifier in frame.collision_ids or ():
            if identifier in self.collided:
                continue
            # Recorded IDs can be cumulative. Only the first appearance is observable.
            self.collided.add(identifier)
            state = self.current.get(identifier)
            self._save(
                ReplayMoment(
                    kind="collision",
                    vehicle_id=identifier,
                    sequence=frame.sequence,
                    start_ms=self.previous_ms,
                    end_ms=self.previous_ms,
                    simulation_time_ms=self.previous_ms,
                    speed_mps=state.speed_mps if state else None,
                    acceleration_mps2=state.acceleration_mps2 if state else None,
                )
            )

    def run(self, run_id: str, trace: MotionTrace) -> ReplayMoments:
        count = matched = 0
        collision_data = False
        previous_sequence: int | None = None
        for frame in trace.frames:
            if previous_sequence is not None and trace.sample_interval_ms:
                elapsed = frame.simulation_time_ms - self.previous_ms
                # The logger samples on the first engine tick at or after the interval.
                tick = ceil(elapsed / (frame.sequence - previous_sequence))
                if elapsed >= trace.sample_interval_ms + tick:
                    self._close_all()
                    self.current.clear()
            self._apply(frame)
            previous_sequence = frame.sequence
            collision_data |= frame.collision_ids is not None
            count += 1
            matched += int(bool(self.current or frame.collision_ids))
        self._close_all()
        return ReplayMoments(
            run_id=run_id,
            experiment_id=trace.experiment_id,
            workspace_id=self.query.workspace_id,
            vehicle_id=self.query.vehicle_id,
            frames=count,
            matched_frames=matched,
            duration_ms=self.previous_ms,
            collision_data=collision_data,
            brakes=self.counts["brake"],
            stops=self.counts["stop"],
            collisions=self.counts["collision"],
            limit=self.query.limit,
            items=tuple(item for ranking in self.best.values() for item in ranking),
        )


class ReplayMomentService:
    def __init__(self, store: ReplayMomentPort) -> None:
        self._store = store
        self._scans = asyncio.Semaphore(2)

    def _scan(self, run_id: str, query: MomentQuery) -> ReplayMoments:
        trace = self._store.trace(run_id, query.workspace_id, query.vehicle_id)
        return _Scan(query).run(run_id, trace)

    async def moments(self, run_id: str, query: MomentQuery) -> ReplayMoments:
        async with self._scans:
            return await asyncio.to_thread(self._scan, run_id, query)
