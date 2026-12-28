# Strategy Lab

[简体中文](../STRATEGY_LAB.md) · [Scenarios](lab-scenarios.md) · [Policies](driving-policies.md) · [Settings](../../configs/lab.yaml)

What would happen if the ego vehicle chose a different response to a braking leader? Run each policy in a fresh instance of the same traffic scenario. Pause the replays on a shared timeline, inspect the observation and the resulting motion, then branch from that frame to try another policy.

## Open the lab

In the traffic desktop, select **Strategy Lab** in the sidebar. For a standalone window, run one of these commands from the repository root. The temporary server listens on the local loopback interface and exits with the window. Completed reports stay on disk.

```bash
uv run --extra sumo --extra ui simharness lab-ui-en
uv run --extra sumo --extra ui simharness lab-ui
```

The first command opens the English interface and the second opens Chinese. The default experiment needs a [local SUMO executable](getting-started.md). Add `--extra highway` when you want to use HighwayEnv. Built-in policies run locally without model credentials. Both engines can consume the same road network and traffic demand. Their dynamics can yield different trajectories.

## Reproduce the on-ramp demo

The [video](../../README.md#strategy-lab) follows the same two cars through a merge. The mainline car is `ego` and the car entering from the ramp is `ramp`.

1. In **New comparison**, select **On-ramp merge** and **SUMO**. Choose **Merging**, then add **Swift**. Run all six policies for 20 s with a 0 s handoff, a 100 m observation radius and a 50 ms decision interval.
2. Select **Merge assist** and click **Make room** below the chart. Click **Split** between **Follow** and **Overview** in the top right of the map. Press play or drag the timeline to move all six rows together.
3. Under **Events**, select **Peak braking** at 4.80 s. Click **Branch here**, change only **Radius (m)** to **15**, and run the comparison again.
4. Select **Merge assist** again and open **Insights**. Compare the merge order and the original trajectory, shown as a dashed line on the chart.

| Recorded run | Mainline car reaches the downstream road | Ramp car reaches the downstream road | First through |
| --- | ---: | ---: | --- |
| Native | 9.25 s | 14.90 s | Mainline |
| Merge assist, 100 m | 12.10 s | 8.30 s | Ramp |
| Merge assist, 15 m after 4.80 s | 10.60 s | 15.15 s | Mainline |

These times come from the recorded SUMO run. The two Merge assist runs share the same trajectory up to 4.80 s. Use **Matched start** to check that your branch does too.

## Walk through the first comparison

1. Choose **New comparison** and run **Braking on a bend** with the defaults. On a fresh installation you can start from a scenario card.
2. Watch each policy finish. The progress panel reports distance and minimum gap for completed runs. The previous report stays available until the new one is ready. Cancelling releases the simulator.
3. Select the balanced policy. Click the minimum TTC event below the chart. The clock aligns the vehicles, curves and decision details. The sensor overlay shows the current neighborhood. The decision panel pairs a request based on the previous frame with its observed outcome.
4. Switch to **Split** and scrub the clock. Compare speed, bumper gap, acceleration and time to collision (TTC).
5. Open **Insights**. Click the speed heatmap, an event marker or the largest speed difference to jump to a frame. White dots mark recorded events. Relative speed in the table is the neighbor's speed minus ego speed.
6. Pause while ego is on the map. Select a policy and click **Branch here**. Try branching at 6 seconds with a radius of 15 m instead of 100 m. Keeping the decision interval at 50 ms isolates the effect of observation range.

The branch report keeps the source policy's trajectory as a dashed line after handoff. If duration and the initial trajectory match, **Insights** compares distance, minimum gap, minimum TTC and hard brakes side by side. Only the immediate parent's chart values and metrics travel with the report, so the file works offline.

The acceleration plot also shows requests for the selected policy. The inspector flags frames when a request was not rejected, the requested and measured accelerations had opposite signs and both magnitudes reached 0.1 m/s². Use **Insights** to jump to the first such frame after handoff. Engine constraints and timing can contribute. A single frame cannot establish the cause.

In **New comparison**, select **Car following**, **Merging** or **Queue release** to load the suggested policies for the scene. **Defaults** restores the original selections without changing the experiment settings. **Clear** keeps just the native reference. Deselect a policy to make room when all six slots are in use.

Choose a policy during replay. Markers such as **Anticipate braking**, **Queue restart** and **Make room** jump to the first accepted request for each rule after handoff. The inspector distinguishes the nearest leader from the vehicle that prompted a preview or merge response. Compare the request with the engine's next frame to see what happened.

| Scenario | Compare | Question |
| --- | --- | --- |
| Braking on a bend | Balanced, IDM, Defensive, Smooth, Preview | Which policies increase minimum clearance, and how much distance do they give up? |
| On-ramp merge | Native, Yield, Merge assist | How much earlier does the ramp vehicle merge? How much later does ego reach the downstream road? |
| Queue at a signal | Balanced, Smooth, Stop & go | How long does ego take to clear the junction after the first observed green? |

The yielding policy requests 12 m/s for ego from 1.5 s up to 9 s, excluding the endpoint. The handoff and decision interval determine which requests are sent. The engine can constrain the resulting motion. Check the command counts and event timeline before attributing a change to the intervention.

## Run without a desktop

Each command below starts an independent comparison. Standard output contains the result paths and metrics. Progress goes to standard error.

```bash
uv run --extra sumo simharness lab --lang en --record-steps
uv run --extra sumo simharness lab --lang en --scenario lab-merge
uv run --extra sumo simharness lab --lang en --scenario lab-merge --drivers merge_assist yield_merge balanced
uv run --extra highway simharness lab --lang en --scenario lab-signal --engine highway
uv run --extra sumo simharness lab --lang en --agent-config configs/headless.rules.yaml
```

Reports default to `artifacts/lab/<report_id>/`. The CLI writes a standalone `report.html` with embedded geometry and telemetry. You can copy that single file to another machine and open it offline. The live page also offers history, HTML, metrics CSV, per-frame CSV, settings JSON and the full JSON report. Launching or branching a simulation requires a local server.

| Option | Effect |
| --- | --- |
| `--config` | Read typed YAML. Defaults to `configs/lab.yaml`. The exported settings JSON is also a valid input. |
| `--scenario` | Switching scenes clears the old pulse, resets the handoff to zero and adds timed yielding on the ramp if a slot is available. |
| `--drivers` | Replace the roster with space-separated policy names. The CLI adds `native` first when omitted. Explicit rosters do not automatically add timed yielding. |
| `--engine` | Choose `sumo` or `highway`. One report compares policies on one engine. |
| `--agent-config` | Load a trusted headless configuration with one binding. It can use rules, a local model, an API or Jev. This executes the specified wrapper. Remote inference can incur fees. |
| `--record-steps` | Store each policy's step requests and resulting local observations for shadow evaluation. |
| `--output`, `--lang` | Set the report root and the initial offline language, `en` or `zh`. |

### Share a specific moment

Select a policy, metric and camera on the live page. Pause at a frame and choose **Export → Offline interactive report**. The file reopens on that frame with the chart, zoom and sensor overlay restored. It contains the entire comparison, including the other policies' frames. Review the data before sharing.

To link to a different moment, append `#ms=8050&driver=balanced&metric=acceleration_mps2&camera=follow` to the browser URL of the portable report. Times in milliseconds snap to 50 ms ticks. Use a `driver` present in the report. Camera options are `follow`, `compare` and `all`. Metrics are `speed_mps`, `gap_m`, `acceleration_mps2` and `ttc_s`.

### Timing, controls and reproducibility

- Choose two to six distinct policies, with `native` first in configuration files. The [nine local policies](driving-policies.md) are `balanced`, `eco`, `swift`, `idm`, `defensive`, `smooth`, `preview`, `queue` and `merge_assist`. The ramp also offers a timed `yield_merge` maneuver. An explicitly configured `agent` takes one slot and controls `ego`. The lab supplies the scenario, radius and decision schedule. The binding supplies the wrapper, Memory and Skills.
- Physics advances every 50 ms. The first observation arrives at 50 ms. Set `duration_ms` between 1,000 and 40,000. Leave at least two ticks after `branch_ms`. Set `decision_ms` between 50 and 2,000. Align times to 50 ms. The engine drives on unscheduled steps. The observation radius `radius_m` ranges from 5 to 300 m.
- The optional `pulse` requests a speed between 0 and 35 m/s for `lead` during `[start_ms, end_ms)`. The default requests 3 m/s from 5 to 9 s. Use `null` to disable it.
- A fresh run starts under native control. A branch rebuilds the scene and replays the source policy's recorded commands through the selected frame. New decisions use the new radius from that observation onward. The process makes no repeat calls to the source model. Internal model memory starts fresh. The scene, engine and pulse must match the source, and ego must be present at the branch.
- To branch from the CLI, set `origin: {report_id: "<parent UUID>", driver: balanced}` and `branch_ms` in your settings. Point `--output` at the root containing the parent report. Keep both `report.json` and `summary.json`.
- `prefix_matches` compares recorded vehicles, signals, ego motion and rejection flags through the branch, at the report's numeric precision. A zero-time handoff checks the first observation. Investigate engine versions, assets and initial state if the check fails.

### Reading the metrics

Distance sums ego speed times the tick duration. Mean speed counts only time with ego present. Bumper gap uses the nearest leader on the same lane and stops at edge boundaries. TTC divides gap by positive closing speed. A dash means the metric was unavailable. Low TTC counts time below 1.5 s. Stopped time counts speed below 0.1 m/s. Each continuous interval with acceleration at or below −3 m/s² counts as one hard brake. The collision flag is 1 if the engine ever reported an ego collision and 0 otherwise.

Under **All metrics**, `rms_jerk_mps3` measures how rapidly acceleration changes after handoff. For consecutive frames, divide the change in measured acceleration by elapsed seconds and take the root mean square. Lower values mean smoother changes. Missing frames and absent vehicles are skipped. A dash indicates missing data, including older reports without this metric.

Other motion metrics cover the entire run. Decision, control and rejection counts start at handoff. Safety metrics use the full engine state so a shorter sensor range cannot hide a close approach. Policies receive only local observations. The peak difference pairs post-handoff ego speeds at the same simulation time, selects the largest absolute difference from native and preserves the sign. Results describe the chosen scenario and settings.

## Evaluate a second agent on the same observations

The `--record-steps` example produces `steps/balanced.jsonl`. Replace `<report_id>` below with the generated directory name. The default handoff is 3,000 ms.

```bash
uv run simharness shadow --trace "artifacts/lab/<report_id>/steps/balanced.jsonl" --agent-config configs/shadow.eco.yaml --vehicle ego --from-ms 3000
```

Shadow evaluation compares proposed actions while retaining the recorded future states. Branch the simulation to measure changes in gap or travel time. See [shadow evaluation](shadow-evaluation.md) and [benchmarks](benchmark.md).

## Sweep observation range and decision interval

```bash
uv run --extra sumo simharness benchmark --config configs/benchmark.sensing.yaml --lang en
```

Each of the nine conditions compares native driving with a balanced policy that takes over at 3 s. The lead car begins receiving speed requests at 5 s. Select a heatmap cell to replay that case. The branch example above changes the radius at 6 s, while the sweep uses the chosen radius from the 3 s handoff. Account for the different control histories when comparing the results.

## Local API

Visit `/lab?lang=en` or `/lab` on the local server. The web API accepts known scenarios and built-in policies. Model paths, arbitrary commands and remote endpoints are excluded. Each server runs one comparison at a time, independently of the regular workspace quota. History is shared by clients using the same report root.

| Request | Result |
| --- | --- |
| `GET /api/v1/lab?limit=12` | Defaults, active job and recent completed reports. Up to 50 entries. |
| `POST /api/v1/lab/reports` | Submit a `LabSpec`. Returns 202 with a job ID, or 409 if busy. |
| `GET /api/v1/lab/reports/{id}/status` | Phase, current policy, progress and completed metrics. |
| `POST /api/v1/lab/reports/{id}/cancel` | Request cancellation at a tick boundary. A save already in progress completes. |
| `GET /api/v1/lab/reports/{id}` | Read a completed `LabReport`. |
| `GET /lab/reports/{id}?lang=en` | Render a portable HTML report. |

Reports contain settings, simulated positions, control intents and outcomes. Optional traces include nearby vehicles and road context. Review simulation data before sharing it. The [decision archive](decision-archive.md) stores raw requests and replies from workspace sessions separately.
