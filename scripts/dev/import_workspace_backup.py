"""Import a legacy desktop workspace and Agent API JSON export."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict, TypeAdapter, ValidationError

from trafficverse.adapters.persistence.file_workspaces import FileWorkspaceRepository
from trafficverse.adapters.persistence.workspaces import WorkspaceCatalog
from trafficverse.domain.errors import TrafficVerseError
from trafficverse.domain.models import AgentApiRecord, WorkspaceRecord


class ExportEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    workspace: WorkspaceRecord
    agent_assets: list[AgentApiRecord]


def read_backup(path: Path) -> WorkspaceCatalog:
    entries = TypeAdapter(list[ExportEntry]).validate_python(json.loads(path.read_bytes()))
    catalog = WorkspaceCatalog(schema_version=1, workspaces={}, agent_apis={})
    for entry in entries:
        workspace_id = entry.workspace.workspace_id
        if workspace_id in catalog.workspaces:
            raise ValueError("Repeated workspace ID in backup.")
        catalog.workspaces[workspace_id] = entry.workspace
        for asset in entry.agent_assets:
            if asset.workspace_id != workspace_id or asset.agent_api_id in catalog.agent_apis:
                raise ValueError("Invalid or repeated preset ID in backup.")
            catalog.agent_apis[asset.agent_api_id] = asset
    return WorkspaceCatalog.model_validate(catalog)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backup", type=Path, help="JSON array of {workspace, agent_assets} entries")
    parser.add_argument(
        "--catalog",
        type=Path,
        default=Path(__file__).resolve().parents[2] / "artifacts/workspaces/catalog.json",
    )
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--replace-untouched-defaults",
        action="store_true",
        help="Allow initial import if the destination contains only pristine example workspaces.",
    )
    modes.add_argument(
        "--add-missing-presets",
        action="store_true",
        help="Add missing API presets to existing workspaces, keeping current settings.",
    )
    args = parser.parse_args()
    try:
        backup = read_backup(args.backup)
        repo = FileWorkspaceRepository(args.catalog)
        if args.add_missing_presets:
            count = repo.restore_missing_presets(backup.agent_apis.values())
            print(f"Added {count} missing API presets.")
        else:
            repo.initialize_from_backup(
                backup, replace_untouched_defaults=args.replace_untouched_defaults
            )
            print(
                f"Imported {len(backup.workspaces)} workspaces "
                f"and {len(backup.agent_apis)} presets."
            )
    except ValidationError:
        parser.exit(1, "Invalid workspace or preset fields in backup.\n")
    except (OSError, ValueError, TrafficVerseError) as error:
        parser.exit(1, f"Import failed: {error}\n")


if __name__ == "__main__":
    main()
