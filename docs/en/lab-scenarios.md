# Three driving experiments in the strategy lab

[中文](../LAB_SCENARIOS.md)

Each policy controls `ego`. Its initial leader is `lead`, and the car behind it is `trail`. Every run starts with the same network, routes, departure plan and seed (42). The scenarios span 40 seconds at 50 ms per step. The [default lab configuration](../../configs/lab.yaml) runs the first 20 seconds once per policy.

Run one command from the repository root and open the resulting `report.html`. The built-in policies run locally without model credentials. After installing HighwayEnv, use `--engine highway` to run the same inputs there.

```bash
simharness lab --scenario lab-brake-wave --engine sumo --lang en
simharness lab --scenario lab-merge --engine sumo --lang en
simharness lab --scenario lab-signal --engine sumo --lang en
```

## Braking wave on a bend

Four cars start in the right lane on a [two-lane road](../../configs/maps/lab-brake-wave), ordered `lead → ego → trail → tail`. The front bumpers are 35 m apart and each car starts at 16.67 m/s. Watch `swift` and `courier` in the passing lane for comparison.

Starting at 5 s, the default lab issues a 3 m/s target speed to `lead` on each step. It releases that control at 9 s. The disturbance applies to every run, including `native`. Set `pulse: null` for an undisturbed trial. Loading the map package directly also leaves the leader under engine control.

Watch the speed curves from 5 to 16 s. The table shows when each car reaches its minimum speed in the `native` run, in simulation seconds.

| Engine | lead | ego | trail | tail |
|---|---:|---:|---:|---:|
| SUMO | 8.05 | 9.35 | 10.25 | 11.10 |
| HighwayEnv | 9.00 | 10.20 | 12.40 | 14.55 |

## On-ramp merge

The [main road and ramp](../../configs/maps/lab-merge) feed `main_0` and `entry_0` into the same downstream lane, `outlet_0`. Which vehicle arrives first? Switching the default configuration to this scenario adds `yield_merge`, a timed intervention requesting 12 m/s for `ego` from 1.5 s until 9 s.

| Engine | Native arrival order | Yielding arrival order |
|---|---|---|
| SUMO | ego 9.25 s, ramp 14.90 s | ramp 8.30 s, ego 12.35 s |
| HighwayEnv | ego 9.65 s, ramp 19.45 s | ramp 9.20 s, ego 13.60 s |

Pause both runs at 9 s to see how yielding affects the ramp vehicle's wait. Arrival means the first frame in `outlet_0`. The connecting lane is still part of the junction.

## Signal queue and release

At the [four-way junction](../../configs/maps/lab-signal), `ego` approaches on `west_in_0` and leaves on `east_out_0`. Its signal ID is `sumo-tls:square:3`. The cross street moves first. The arterial has red from 0 to 12 s, green from 12 to 31 s, amber from 31 to 34 s and one second of all-red before the 35 s cycle repeats.

Inspect the queue at 11.5 s and watch each car start after green at 12 s. In the native run, `ego` reaches the exit lane at 16.80 s in SUMO and 18.10 s in HighwayEnv. Set `duration_ms` to `40000` to watch `late_south` depart at 6 s, wait and cross on the next side-street green.

## Reproduce the runs

These are sample simulation times from SUMO 1.27.1 and HighwayEnv 1.10.2. Car-following and yielding rules differ between engines. The integration checks cover arrival order, stopping, release and collision reports without requiring identical trajectories.

Each package keeps its vehicle parameters and departures in `.rou.xml`. For road or signal changes, edit the [network generator](../../scripts/maps/generate_lab_networks.py). Put SUMO 1.27.1's `netconvert` on `PATH` for a reproducibility check. Check mode leaves the network files untouched.

```bash
python scripts/maps/generate_lab_networks.py --check
python -m pytest -q tests/unit/maps/test_lab_packages.py
python -m pytest -q -m integration tests/integration/traffic/test_lab_scenarios.py tests/integration/traffic/test_shared_lane.py
```

Omit `--check` to rebuild the three `.net.xml` files. To exercise both engines, install the project's SUMO, HighwayEnv and testing dependencies, make `sumo` available on `PATH`, and set `TRAFFICVERSE_SUMO_PACKAGE_INTEGRATION` to `1`.
