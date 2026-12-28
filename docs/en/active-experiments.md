# Active experiments and capacity recovery

[中文](../ACTIVE_EXPERIMENTS.md)

Open **Simulation Setup → Active experiments** to see experiments across all workspaces on the connected backend. You can reconnect after closing the desktop if that backend is still running. The dialog refreshes every two seconds while open.

## Recover a blocked launch

The backend runs one experiment at a time. When starting or resuming would exceed this limit, the desktop opens the dialog and keeps your experiment ID and settings.

1. Find the **Running** card. Check its workspace, scene and experiment ID. An experiment waiting for actions can hold the slot even when its frame number is stationary or its hosted agent has paused.
2. To monitor the existing experiment, enter its workspace and choose **Reconnect**. This restores the live subscription and binds Agent Connection to the same experiment. Reconnecting neither starts inference nor advances the simulation. Live counters accumulate from the time of reconnection.
3. To retry your own launch, choose **Pause** or **End experiment** on the running card. The confirmation shows the workspace and full experiment ID, with Cancel selected by default. Pausing keeps the engine and current frame. Ending closes the engine and its hosted agent. You can also end a **Ready** experiment to release the engine without starting it.
4. Once the slot is available, choose **Retry launch** or **Resume** on your experiment. Both actions reuse its ID. If another client takes the slot first, the list refreshes and you can retry again.

Pausing or stopping a session on the **Agent Connection** page leaves the simulation running. Pause or end the experiment itself to release capacity. After resuming an externally stepped experiment, resume its hosted agent if needed or continue submitting actions from the external client.

## Status and API

`GET /api/v1/experiments/active` lists runtime instances in the connected backend process. Running experiments appear first. The list includes preparing, ready, running, paused and stopping experiments across workspaces. It omits unprepared, completed and failed experiments. Restarting the backend clears the runtime directory. Saved simulation history remains separately available.

Each row contains `experiment_id`, `workspace_id`, `workspace_name`, `scenario_id`, `map_id`, `configuration_id`, `run_kind`, `status`, `simulation_time_ms`, `latest_sequence`, `speed_multiplier`, `external_stepping` and `agent_status`. The response excludes model settings, credentials, vehicle details and file paths. A deleted workspace can still be identified by ID. Desktop reconnection requires a known map ID.

| Action | Endpoint | Result |
|---|---|---|
| Reconnect | `GET /api/v1/experiments/{id}`, then subscribe over WebSocket | Verifies the experiment, workspace and state before receiving the current snapshot |
| Pause | `POST /api/v1/experiments/{id}/pause` | Releases capacity while preserving the engine and current frame |
| Retry | `POST /api/v1/experiments/{id}/start` or `/resume` | Requests the slot for a ready or paused experiment, respectively |
| End | `POST /api/v1/experiments/{id}/stop` with `{}` | Ends this experiment and releases its hosted agent's step control |

The hosted agent is the session managed by the backend. A standalone CLI or third-party client can call the step API directly, so `agent_status=idle` does not rule out an external controller. Outstanding model requests may still return after the experiment ends. SimHarness discards late actions and leaves external processes alone.
