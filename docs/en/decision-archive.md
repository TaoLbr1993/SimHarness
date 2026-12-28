# Review an Agent decision

[中文](../DECISION_ARCHIVE.md) · [Agent connection](agent-connection.md)

To investigate why a vehicle slowed down, open its recorded observation, model request, response and validated action. You can reopen an archive after restarting the backend. Reading saved decisions never starts a simulation or calls a model.

## Find a decision in the desktop app

1. Open a saved simulation result in your workspace. Select **Agent decision history** beside the results metrics.
2. Pick the session. A run can have several Agent connections. The session bar shows the decision count and simulation time range.
3. Select a group. To locate an event, change **Latest** to **Through time** or **Through frame**, enter seconds or an input frame number, then select **Find**. Results include the chosen bound and appear newest first.
4. Pick a vehicle in the card view to inspect its neighbors, memory, skills and action status. The raw view shows separate tabs for the observation, model request, response and validated actions.

Suppose the engine steps every 50 ms and a group makes decisions at 1000 and 1200 ms. Looking through 1.150 seconds returns the 1000 ms decision first. The input frame shows what the driver saw before issuing the action. Its effect appears on a later frame. Check the submission outcome too, since an action can pass validation and still be discarded.

## What the archive contains

Desktop-managed sessions write to `artifacts/agent-sessions/<experiment_id>/<session_id>/<record_id>.json`. The backend checks the workspace against the formal run's `configuration.json` and obtains the experiment ID from `run.json`. Record numbers are scoped to a session.

- If an older run lacks a workspace or experiment ID, the desktop disables the button. Missing trajectory replay files do not prevent decision lookup.
- A run without a desktop-managed Agent usually has no archived decisions. External programs and headless `steps.jsonl` logs are separate.
- The reader skips individual files that are damaged, exceed 4 MiB or contain a mismatched record ID. Older records can still open in the raw view without card previews. Content truncated during capture cannot be restored.
- Preserve the matching run and session directories when moving an archive. Review raw requests and responses for sensitive experiment data before sharing.

## Read-only REST API

All paths below are relative to `/api/v1/simulations/{run_id}/agent-sessions`. Send a `GET` with the required `workspace_id` query parameter.

| Path | Other query parameters | Response |
|---|---|---|
| Base path | `offset`, `limit` | `DecisionArchiveSessions` with session summaries and `next_offset` |
| `/{session_id}/decisions` | `group_name`, `at_ms`, `at_sequence`, `before_id`, `limit` | `DecisionPage` with matching summaries and `next_before_id` |
| `/{session_id}/decisions/{record_id}` | None | `DecisionRecord` with the captured text and any available previews |

Lists default to 20 items and accept up to 50. Time and frame filters are inclusive upper bounds. If you send both, a record must meet both. To read older decisions, keep the same filters and pass `next_before_id` as `before_id`. The total counts valid records matching the filters. An unavailable record or mismatched workspace returns 404. Out-of-range query values return 422.
