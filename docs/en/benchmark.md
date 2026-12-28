# Batch benchmarks and regression checks

[中文](../BENCHMARK.md) · [Experiment scenarios](lab-scenarios.md) · [Default plan](../../configs/benchmark.yaml)

Run the suite from the repository root. The default plan starts 13 isolated SUMO runs across braking, merging and signal-controlled traffic. It uses local policies and requires no desktop, API server or model credentials.

```bash
simharness benchmark --lang en
```

Open the `html` path printed on stdout. Expand a driver to inspect its checks, select **Needs attention** to filter the results, or choose **Open replay** to review the traffic and decisions for one case. Progress goes to stderr.

## Compare local driving policies

```bash
simharness benchmark --config configs/benchmark.policies.yaml --lang en
```

The [policy plan](../../configs/benchmark.policies.yaml) reproduces the Car following, Merging and Queue release selections in Strategy Lab. Its 17 SUMO runs check collisions, minimum clearance, hard braking and RMS jerk. Use `--baseline` to compare with a previous run. Reassess the thresholds if you switch engines. To add an agent to a full case, remove one non-native driver before passing `--agent-config`.

## Sensing radius and decision interval

```bash
simharness benchmark --config configs/benchmark.sensing.yaml --lang en
```

The [sensing experiment](../../configs/benchmark.sensing.yaml) crosses three radii (15, 30 and 100 m) with three decision intervals (50, 200 and 500 ms). Each combination runs both Native and Balanced, for 18 SUMO runs of 20 seconds each. Balanced takes over at 3 seconds. The lead vehicle receives a speed request of 3 m/s from 5 to 9 seconds. Physics advances every 50 ms, with native driving between decisions.

The heatmap opens on minimum clearance for Balanced. Read across a row to compare intervals or down a column to compare radii. Switch to hard braking episodes, time spent below the TTC threshold, distance or minimum TTC. Lighter cells indicate larger values. Hover or focus a cell to compare its speed trace and metric with Native under the same conditions. Open a cell to replay the case offline.

Each grid fixes the driver, engine, scene, map checksum, duration, takeover time and intervention. A grid appears only when at least two radii and two intervals overlap. Missing combinations, incomplete observations, mismatched initial trajectories and unavailable metrics display a dash. Measured zeroes remain 0. Colors apply within the current grid and metric. The checks below the heatmap still apply to each run independently.

## Compare with an earlier run

Pass the first run's `summary` path as the baseline. Replace `<run_id>` with the directory name from that run.

```bash
simharness benchmark --lang en --baseline "artifacts/benchmarks/<run_id>/summary.json"
```

Each driver is compared with its own previous results. The engine, scenario inputs, duration, takeover time, observation radius, decision interval and braking pulse must match. Adding a driver preserves comparisons for existing drivers. A new driver has no historical match. Keep engine and model versions consistent across machines when reproducibility matters.

The default regression allowance for `min_gap_m` is 0.25 m. A previous minimum gap of 2 m permits 1.75 m this time. A gap of 1.74 m counts as a regression. Each condition stands on its own, so a good score on one metric cannot offset a failure elsewhere.

## Configure a suite

Copy [benchmark.yaml](../../configs/benchmark.yaml) and supply the edited file with `--config`. Each item in `cases` is an independent lab configuration. To cover both engines, copy a case and change its `engine` to `highway`. Group drivers under identical conditions in a single case, with `native` first.

| Setting | Meaning |
|---|---|
| `limits` | Absolute requirements for every run. Set at least one. |
| `max_regression` | Allowed deterioration in the original metric units when a baseline is supplied. |
| `min_gap_m`, `min_ttc_s`, `distance_m` | Lower bounds for minimum clearance, minimum time to collision and distance travelled. |
| `collisions` | Ego collision flag. A value of 1 means the engine reported a collision involving ego during this run. A value of 0 means none was reported. The default limit is 0. |
| `hard_brakes`, `rejected` | Upper bounds on hard braking episodes and rejected ego commands after takeover, respectively. |
| `peak_braking_mps2`, `risk_ms`, `stopped_ms` | Upper bounds on maximum deceleration, time with TTC below 1.5 s and time stopped. |
| `rms_jerk_mps3` | Upper bound on the root mean square rate of change of measured acceleration after handoff, in m/s³. |

Metrics describe `ego`. Continuous braking at or above 3 m/s² counts as one hard braking episode. Clearance can be unavailable with no same-lane leader, and TTC can be unavailable when the gap never closes. Missing values, mismatched initial trajectories, incomplete observation windows and agent runs without any accepted commands cannot pass. These example limits are for software regression tests and do not establish real-world driving safety.

Both engines track the set of vehicles involved in collisions throughout the run. The replay marks the first reported collision involving ego. Further collisions leave `collisions` at 1. The exported `decisions`, `controls` and `rejected` metrics count only new decisions, commands and rejections after the current policy takes over.

An explicit `--agent-config` adds an `agent` run to every case. Supply a trusted headless configuration with a single binding. Only `ego` receives agent commands. The lab sets the scene, observation radius and decision interval. Check `decision_ms` before using a paid model endpoint.

Yielding and custom agents each require at least one accepted command. For example, a handoff at 9 s misses the merge policy's entire yielding window. The checks for that run are inconclusive even when distance and gap meet their targets.

## Artifacts and exit codes

Each invocation creates a fresh directory under `--output`, which defaults to `artifacts/benchmarks`. Keep the entire directory together when sharing offline replays.

| File | Contents |
|---|---|
| `index.html` | Offline dashboard with an English/Chinese toggle |
| `summary.json` | Baseline file with inputs, asset fingerprints, metrics and checks |
| `summary.csv` | All metrics for each driver |
| `checks.csv` | Actual value, target, reference, change, status and reason per check |
| `reports/<report_id>/report.html` | Interactive scenario replay. The adjacent `report.json` contains frame data. |

| Exit code | Meaning |
|---:|---|
| 0 | Every required check passed. |
| 1 | A limit failed or a metric regressed. |
| 2 | A configuration, baseline file, environment or runtime error occurred. |
| 3 | No definite failure, but at least one check was inconclusive. |

Runtime errors take precedence over failed checks, which take precedence over missing comparisons. CI can use the exit code and archive the complete run directory.
