# Jump to key moments in a saved replay

[中文](../REPLAY_MOMENTS.md) · [Agent decision history](decision-archive.md) · [Shadow evaluation](shadow-evaluation.md)

Find the vehicle that braked sharply, then inspect the Agent's earlier requests. This view only reads an existing structured replay. It never starts an engine or calls a model.

## Explore a recording

1. Open a saved simulation with structured replay data. Select **Key moments** next to the summary metrics to scan that recording.
2. The timeline has tracks for hard braking, near stops and collision flags. A bar spans an episode. Its dot marks the frame to open. Click a dot to select a row, or use the table to distinguish vehicles at the same time. **All** orders results by time. Each category uses its own ranking.
3. Double-click a row or choose **Open replay**. The player pauses on the recorded frame. Play continues from there and restart returns to this playback's starting point. Exit and use the standard replay button to start at the beginning of the full recording.
4. Choose **Prior decisions** to inspect saved Agent activity. For an event on frame N, the initial filter includes observations through frame N−1. Change session and group to inspect the cards or raw inputs and outputs. A run without saved Agent decisions still supports replay.

The archive displays earlier group decisions. Check the vehicle ID, requested control and submission status. Timing alone does not establish causality.

## Filter and interpret results

Enter an exact vehicle ID or select a row and choose **Only this vehicle**. Leave the field blank to include all vehicles. After editing thresholds, click **Find moments** to rescan. Category buttons switch among the current results locally.

| Category | Default rule | Anchor and ranking |
|---|---|---|
| Hard braking | Acceleration at or below −3.00 m/s² for at least 0.20 s | First frame at peak deceleration, strongest first |
| Near stop | Speed at or below 0.30 m/s for at least 1.00 s | First frame in the interval, longest first |
| Collision flag | First appearance in the engine's recorded `collision_vehicle_ids` | One flag per vehicle, earliest first |

Duration runs from the first to the last qualifying sample. One sample alone cannot meet a positive duration threshold. Unchanged vehicle states persist between snapshots. A vehicle leaving, crossing the threshold or an evident sampling gap ends an interval. Near stops can include slow movement. Braking between recorded samples can be missed.

Collision identifiers can persist across frames. Two vehicles may belong to a single collision, so this count measures flagged vehicles. A dash indicates missing collision data in an older file. Distance, speed and deceleration are never used to infer collisions.

The desktop shows up to 20 results per category. Category totals include every matching event. Restricting the search to one vehicle reranks its complete trace. Running totals in the player begin at the seek point. The full-run summary stays unchanged.

## Local REST API

```http
GET /api/v1/simulations/{run_id}/moments?workspace_id={workspace_id}&vehicle_id=ego&limit=20
```

Use the historical result's `run_id` and corresponding `workspace_id`. Optional parameters include `vehicle_id`, `brake_mps2` (positive magnitude), `brake_ms`, `stop_mps`, `stop_ms` and `limit` (1 to 100 per category). Responses include `frames`, `matched_frames`, `brakes`, `stops`, `collisions`, `collision_data` and `items`. Pass `items[].simulation_time_ms` to the existing replay endpoint as `from_time_ms` to load a window starting at that frame.

The service checks the workspace, experiment and replay manifest, then reads selected Parquet columns in batches. It creates no persistent index. Replay seeks start from the nearest preceding snapshot and apply subsequent deltas. A missing recording, missing run identity or a standalone headless `steps.jsonl` cannot supply this view.
