# Nine local driving policies

[中文](../DRIVING_POLICIES.md) · [Headless runs](headless-run.md) · [Memory and skills](memory-and-skills.md)

How does a driver respond when the car ahead brakes? All nine policies use the same local observations as an external agent. They run without a model server or API key. Strategy Lab also offers a native reference (`native`) and a timed yielding maneuver (`yield_merge`).

## Choose an experiment

| Question | Policy | Agent wrapper | What to inspect |
|---|---|---|---|
| How does closing speed affect the gap? | IDM `idm` | `IdmDriver` | Dynamic gap as ego approaches its leader |
| How much distance does a longer braking margin cost? | Defensive `defensive` | `DefensiveDriver` | Reaction time and the difference in stopping distances |
| Can a driver reduce abrupt changes in acceleration? | Smooth `smooth` | `SmoothDriver` | Actual acceleration and RMS jerk under All metrics |
| Can a driver respond to braking two cars ahead? | Preview `preview` | `PreviewDriver` | The vehicle prompting the slowdown and the nearest leader |
| Can a queue get moving earlier? | Stop & go `queue` | `QueueDriver` | Low-speed following, restart and junction exit times |
| Can a driver yield without a timetable? | Merge assist `merge_assist` | `MergeAssistDriver` | Converging vehicle, temporary speed target and order of arrival |

```bash
simharness lab --lang en --drivers balanced idm defensive smooth preview
simharness lab --lang en --scenario lab-merge --drivers yield_merge merge_assist balanced
simharness lab --lang en --scenario lab-signal --drivers balanced queue smooth
simharness run --config configs/headless.policy-fleet.yaml
```

The first three commands run each policy independently on the same ego vehicle. The CLI adds a native reference. The [fleet example](../../configs/headless.policy-fleet.yaml) runs six policies on six vehicles in one merge scenario. Merge assist drives the mainline ego while the engine controls the first ramp car. Use separate runs to isolate a policy change and a shared run to observe how drivers interact.

## Run a driver or compare it with others

After [setting up SUMO](getting-started.md), run these commands from the repository root.

```bash
uv run simharness run --config configs/headless.rules.yaml
uv run simharness lab --agent-config configs/headless.rules.yaml
```

The first command puts `BalancedDriver` in charge of `ego` on a curved road. The engine drives the other vehicles. The run takes 160 steps, including the first step to obtain observations. Each line in `artifacts/headless/<run ID>/steps.jsonl` pairs the submitted `request.actions` with the resulting `response.observations`.

The second command repeats the same scenario for each driver in the [lab configuration](../../configs/lab.yaml). By default the engine drives for the first three seconds. From 5 to 9 seconds the lab asks the lead vehicle to slow to 3 m/s. Open the `report.html` path printed by the CLI and compare minimum clearance, peak braking and distance traveled. The example `agent` uses the same policy as `balanced`, so their speed traces should match. With HighwayEnv installed, append `--engine highway` to repeat the comparison.

## Three basic styles

In the [example YAML](../../configs/headless.rules.yaml), keep the `trafficverse.agent_harness.models.rules:` prefix and change the class name.

| Policy | Class | Cruise target as a share of the lane limit | Time headway | Standstill gap | Max acceleration | Routine braking limit |
|---|---|---:|---:|---:|---:|---:|
| Eco `eco` | `EcoDriver` | 82% | 2.10 s | 3.5 m | 1.1 m/s² | 2.4 m/s² |
| Balanced `balanced` | `BalancedDriver` | 93% | 1.55 s | 2.5 m | 1.9 m/s² | 2.9 m/s² |
| Swift `swift` | `SwiftDriver` | 100% | 1.15 s | 2.0 m | 2.8 m/s² | 3.4 m/s² |

The desired bumper gap equals the standstill gap plus ego speed times the time headway. At 10 m/s the three drivers aim for 24.5, 18 and 13.5 metres respectively. Eco favors a lower cruise speed and gentler acceleration. The lab does not estimate energy use from these settings.

These three styles find the closest same-lane leader within the observation radius. They use bumper clearance, relative speed and the leader's acceleration to adjust the gap, taking the smaller of the cruising and following requests. All nine policies share an urgent braking rule. It reserves one second of closing distance and can request up to 6 m/s² of braking. The engine, vehicle type and scenario determine the actual response.

## How the other six policies decide

- **IDM** uses a fourth-power free-road term and a squared gap term. Its desired speed is the lane limit. It uses a 1.5 s headway, 2 m standstill gap, 1.6 m/s² acceleration and 2 m/s² comfortable braking. Closing in increases the dynamic desired gap.
- **Defensive** allows a 1.75 s reaction time and 3 m standstill gap. It assumes ego brakes at 3 m/s² and its leader at 4.5 m/s², adding any excess ego stopping distance to the desired gap.
- **Smooth** starts from the measured acceleration and physics step. The requested acceleration ramps at 1.2 m/s³ under normal acceleration or 2.4 m/s³ when braking is involved. Urgent braking, zero speed limits, preventing reverse motion and engine constraints take priority, so actual rates can be higher.
- **Preview** checks the two nearest visible vehicles ahead in the same lane. It projects observed braking 1.25 s ahead. With just one leader it checks that vehicle. Without observed braking it follows the Balanced rule.
- **Stop & go** shortens low-speed headway when its leader is moving at 5 m/s or less and the gap is at most 20 m. It uses the leader's acceleration to restart and holds at rest close to a stationary leader.
- **Merge assist** projects the motion of vehicles approaching from either side onto the ego vehicle's local axes. It lowers the speed target progressively if a path converges ahead within five seconds at current speed and heading. The estimate uses no vehicle names, signal phases or future routes. Curves, intersections and abrupt maneuvers can make the projection inaccurate.

## Interpret a decision

Call `trafficverse.controllers.driving_policies.decide("eco", observation)` in Python to get a `DrivingDecision` with a `command` and a stable `reason`. When Agent decision tracing is active, each wrapper also records an explanation for every vehicle.

| Reason | Meaning |
|---|---|
| `accelerate` | Accelerate toward the cruise target |
| `cruise` | Hold speed near the target |
| `speed_limit` | Slow down to the cruise target |
| `follow` | Adjust the gap based on the leader's motion |
| `idm_follow`, `stopping_distance` | Use a dynamic gap or reserve braking distance |
| `jerk_limit`, `anticipate` | Limit acceleration changes or respond to braking ahead |
| `queue_follow`, `queue_start` | Follow at low speed or respond to a restarting leader |
| `make_space` | Adjust the target speed for a converging vehicle |
| `brake` | Brake for a close leader, rapid closing or a strong braking demand |
| `stop` | Hold at rest |
| `yield_engine` | Return control to the engine for this step because the observation is incomplete |

`target_speed_mps` is the cruise target. The optional fields `leader_id`, `gap_m`, `desired_gap_m` and `closing_speed_mps` describe the observed leader, measured gap, desired gap and closing speed. Positive closing speed means the gap is shrinking. These fields are empty when there is no visible leader. A lane limit of zero calls for a stop. A missing limit or an unreliable same-lane position or leader gap causes the policy to defer to the engine.

The policies only request longitudinal acceleration and leave engine safety settings intact. The optional `influence_id` identifies the observed vehicle that triggered a preview or merge response. It can differ from the actual same-lane `leader_id`. No policy reads signal phases. Vehicles beyond the observation radius or on another lane segment cannot serve as direct leaders. Check the actual trajectory in each scenario.

## Enter your own Agent

`run` supports multiple groups of vehicles with non-overlapping assignments. Set `decision_interval_ms: 0` for a decision on every frame. At a 50 ms step, an interval of 150 ms means the engine drives the two frames between decisions.

`lab --agent-config` accepts a valid headless configuration with exactly one binding. The lab assigns that binding to `ego` and uses the lab's own scenario, `radius_m` and `decision_ms`. It keeps the wrapper, model settings, memory, skills and skill directory. Context-aware models can read memory and skills. All nine local policies use only the current observation.

The engine takes over for a step if the model fails, returns duplicate actions, targets another vehicle or emits non-finite numbers. With memory enabled, the next decision can inspect the requested action and the following vehicle state. Use trusted configuration files because the CLI loads the specified Python class. If you select a hosted model, each scheduled decision can incur API charges.
