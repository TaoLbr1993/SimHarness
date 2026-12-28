# Import an OpenDRIVE preview

[中文](../MAP_ASSET_CATALOG.md)

Upload an `.xodr` file as the multipart field `file` at `POST /api/v1/maps/import`. The response contains a `job_id`. Check `GET /api/v1/maps/import/{job_id}` until the job reports `SUCCEEDED` or `FAILED`.

On success, use the returned `map_id` to read the road geometry at `GET /api/v1/maps/{map_id}/network` and the asset manifest at `GET /api/v1/maps/{map_id}/manifest`. Invalid geometry, broken references or failed checksum checks leave the map unpublished. A failed job includes `error_code` and `errors`. A client can stop waiting without cancelling the shared import.

An entry labelled `OpenDRIVE preview` has passed the preview asset checks when `validated` is true. Uploading the road geometry does not run a SUMO conversion. Manifest 1.1 records this explicitly with `sumo_version: not-generated` and `sumo_generation_command: not-run`. Attempts to launch the preview as a traffic simulation return `MAP_ASSET_INVALID`.

Use a complete `.sumocfg` package for a 2D experiment. The [strategy lab scenarios](lab-scenarios.md) include three runnable examples. Town04 co-simulation requires its own validated bundle with matching source and runtime versions.
