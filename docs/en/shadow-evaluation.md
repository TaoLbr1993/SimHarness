# Evaluate a new policy on recorded observations

[中文](../SHADOW_EVALUATION.md) · [Driving policies](driving-policies.md)

Would a new policy ask the same vehicle to brake earlier? Shadow evaluation feeds recorded local observations to a candidate and compares its proposals with the original requests. It reads a local trace without launching a simulation, submitting controls or changing the trace.

**Shadow proposals are never executed.** An engine may also have rejected a recorded request. To compare actual speed, collisions, headway or throughput, run each policy in control of the simulation.

## Try two local policies

Run these commands from the repository root. Skip the first step if you already have a headless `steps.jsonl`. Only recording the trace requires an engine.

```bash
uv run simharness run --config configs/headless.rules.yaml
```

Use the printed `steps_file` path for `--trace`. The [Eco candidate](../../configs/shadow.eco.yaml) evaluates observations recorded while the [Balanced policy](../../configs/headless.rules.yaml) controlled `ego`. Neither requires an API key.

```bash
uv run simharness shadow --trace "artifacts/headless/<run ID>/steps.jsonl" --agent-config configs/shadow.eco.yaml --vehicle ego
```

Open the printed `report.en.html` path. Check coverage and fallbacks before inspecting peak differences. For example, a proposal of −0.6 m/s² against a recorded request of +0.4 m/s² yields a delta of −1.0 m/s². Use `--agent-config configs/headless.rules.yaml` to check whether the original policy reproduces its requests.

## Start at the Strategy Lab handover

The [default experiment](../../configs/lab.yaml) runs for 20 seconds in 50 ms steps. SUMO drives for the first three seconds. The Balanced policy takes control of `ego` at `branch_ms: 3000`. Record the local observations for each policy to check whether Balanced reproduces its requests after handover.

```bash
uv run simharness lab --config configs/lab.yaml --record-steps
```

Replace the example trace path in both commands with the printed `steps.balanced` path. The second command starts at the handover.

```bash
uv run simharness shadow --trace "artifacts/lab/<report ID>/steps/balanced.jsonl" --agent-config configs/headless.rules.yaml --vehicle ego
uv run simharness shadow --trace "artifacts/lab/<report ID>/steps/balanced.jsonl" --agent-config configs/headless.rules.yaml --vehicle ego --from-ms 3000
```

| Input window | Frames compared | Identical requests | Shadow only |
|---|---:|---:|---:|
| Full trace | 399 | 340 | 59 |
| From 3000 ms, inclusive | 340 | 340 | 0 |

The first aligned input in this trace is at 50 ms. SUMO drove during the 59 frames from 50 through 2950 ms, so the trace has no external requests for `ego` in that interval. If you change the handover time, use that experiment's `branch_ms` as `--from-ms`. Frames without recorded requests at or after the threshold remain eligible.

## Select vehicles and control cost

| Option | Behavior |
|---|---|
| `--trace` | Local `steps.jsonl` from one headless run or `steps/<driver>.jsonl` from Strategy Lab. |
| `--agent-config` | Trusted local headless YAML with exactly one binding. Model settings, Memory and Skills are supported. |
| `--vehicle` | An exact recorded ego ID overrides binding selectors. Otherwise use vehicle IDs, automation levels or all vehicles from the binding. Nearby vehicles remain in each observation. |
| `--from-ms` | Minimum simulation time of the pre-decision observation, inclusive. Non-negative integer in milliseconds, default 0. |
| `--stride` | Sample every Nth eligible frame starting with the first match at or after the threshold. Default 1, range 1 to 100000. |
| `--limit` | Maximum sampled frames. Default 500, range 1 to 10000. All matched vehicles in a frame are submitted as one group to the wrapper. |
| `--output` | Output root, default `artifacts/shadow`. Each evaluation gets its own directory. |

The configuration loads a Python wrapper. Choosing a hosted model sends selected observations and context to that service and may incur charges. Start with `--vehicle ego --stride 10 --limit 3`. The frame limit does not cap spending or HTTP calls. Some wrappers query a model separately for each vehicle.

## Read the results

- `report.html` and `report.en.html` are static Chinese and English reports. Each chart shows up to 160 windows in sample order. Each window retains the signed delta with the largest absolute value. Only paired numeric values qualify. Speed and acceleration have separate rankings. The table shows the first differing vehicle in each of the ten frames with the most disagreements.
- `comparisons.csv` has one row per selected vehicle observation, using the input frame's sequence and time. The five categories are `identical`, `different`, `recorded_only`, `shadow_only` and `both_defer`. Equality compares the complete request exactly, including lane changes and stops. A leading apostrophe protects IDs that could be interpreted as spreadsheet formulas.
- `summary.json` includes coverage, fallback counts, failures, input quality and rankings. Coverage uses all selected observations on sampled frames as the denominator. A disagreement means different requests or a request on just one side. Recorded rejection events are flagged separately. Their absence cannot establish execution.
- Frame latency includes context retrieval, wrapper decisions and validation. Every vehicle row repeats that frame's `decision_ms`. Use `timing_ms` in the summary for frame-level statistics.

## Alignment, memory and limits

Each line stores a request and the observation returned after that step. The response on line N supplies the input for the request on the next line. The first empty request and the final observation have no counterpart. A complete 160-step trace provides at most 159 decisions. Pairs require consecutive sequences, the same experiment and increasing simulation time. Older SUMO traces may place individual vehicle sequences one step ahead. Alignment uses the enclosing frame sequence.

The candidate sees the stored local observations. The file cannot reveal further clipping done in memory by the original group or vehicles outside the recorded scope. Sampling follows CLI options. The candidate's map, run length, observation radius and decision interval do not change playback. A gap in recorded requests can reflect the original schedule and can account for disagreements even with the same model.

The reader still validates and pairs the warm-up records. They trigger no model calls, Skill reads or Memory writes and do not count toward the stride or limit. In `summary.json`, `from_ms` is the requested threshold and `trace.warmup_frames` counts aligned inputs before it. Adding `--stride 10 --limit 3` to the second shadow command above selects inputs at 3000, 3500 and 4000 ms.

Memory is off by default. When enabled, it starts empty and stores only past observations, original requests or deferrals, and recorded next states and events. This includes valid transitions skipped by the sampling stride after the threshold. Damaged lines, truncation, sequence gaps and foreign experiments interrupt pairing and reset context. Exceptions, duplicate controls, unassigned vehicles and invalid proposals defer the entire sampled group. Intentional deferrals and errors swallowed by a wrapper count as fallbacks. Only surfaced exceptions and invalid output count as failed frames.

The reader streams lines and rejects individual lines over 16 MiB. Output stops before a complete frame would exceed 100000 CSV rows. The summary records `stop_reason` as end of file, frame limit or row limit. If no selected observation can be paired, the command returns an error without publishing an empty report.
