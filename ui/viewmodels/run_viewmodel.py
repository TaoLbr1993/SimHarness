"""Run-page state and commands, independent from concrete widgets."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse
from uuid import UUID

from PySide6.QtCore import QObject, QTimer, Signal

from ui.api_client import RealtimeClient, RestApiClient
from ui.api_client.scenario_generator import ScenarioGeneratorClient
from ui.models import (
    AgentApiSummary,
    ControlAvailability,
    Envelope,
    ExperimentStatus,
    ExperimentView,
    LiveMetrics,
    MapImportJob,
    MapManifest,
    MapSummary,
    ReadinessResponse,
    ReplayRecord,
    ReplaySummary,
    ReplayWindow,
    SimulationConfigurationDraft,
    SimulationConfigurationView,
    Vehicle,
    WorkspaceOverview,
    WorkspaceSummary,
    WorldState,
)
from ui.models.map_selection import MapSelectionBounds
from ui.models.protocol import ActiveExperimentView
from ui.scene_language import Language, normalize_language, text
from ui.viewmodels.active_experiments import CAPACITY_MESSAGE

_AUTOMATION_LEVELS = ("L0", "L1", "L2", "L3", "L4", "L5")
_SNAPSHOT_RECOVERY_INTERVAL_MS = 1_000
_RunKind = Literal["simulation", "test"]


class RunViewModel(QObject):
    workspace_catalog_changed = Signal(object)
    workspace_selected_changed = Signal(object)
    workspace_overview_changed = Signal(object)
    workspace_context_changed = Signal(object)
    agent_catalog_changed = Signal(object)
    map_catalog_changed = Signal(object)
    map_manifest_changed = Signal(str, object)
    asset_network_changed = Signal(str, object)
    selected_map_changed = Signal(str)
    network_changed = Signal(object)
    live_network_changed = Signal(object)
    vehicles_changed = Signal(object)
    collisions_changed = Signal(object)
    traffic_lights_changed = Signal(object)
    component_health_changed = Signal(object)
    experiment_status_changed = Signal(str)
    experiment_id_changed = Signal(str)
    simulation_time_changed = Signal(int)
    live_metrics_changed = Signal(object)
    control_availability_changed = Signal(object)
    connection_changed = Signal(str)
    monitor_requested = Signal()
    capacity_conflict = Signal()
    history_catalog_changed = Signal(object)
    replay_record_changed = Signal(object)
    replay_network_changed = Signal(str, object)
    replay_window_changed = Signal(object)
    notification = Signal(str, str)
    generation_state_changed = Signal(bool, str)
    scene_generation_failed = Signal(str)
    generated_scene_selected = Signal(str)
    scene_draft_ready = Signal(object)
    scene_preview_ready = Signal(bytes)
    scene_preview_failed = Signal(str)
    publication_state_changed = Signal(bool, str)
    scene_published = Signal(str)
    revision_state_changed = Signal(bool, str)

    def __init__(
        self,
        rest: RestApiClient,
        realtime: RealtimeClient,
        scenario_id: UUID,
        parent: QObject | None = None,
        *,
        generator: ScenarioGeneratorClient | None = None,
    ) -> None:
        super().__init__(parent)
        self._rest = rest
        self._realtime = realtime
        self._scenario_id = scenario_id
        self._generator = generator or ScenarioGeneratorClient(self)
        self._scene_language: Language = "en"
        self._generation_busy = False
        self._pending_generated_map_id: str | None = None
        self._draft_task_id: str | None = None
        self._draft_preview_loaded = False
        self._published_draft_map_id: str | None = None
        self._revision_source_id: str | None = None
        self._generator.draft_ready.connect(self._scene_draft_ready)
        self._generator.preview_ready.connect(self._scene_preview_ready)
        self._generator.preview_failed.connect(self._scene_preview_failed)
        self._generator.succeeded.connect(self._generated_scene_published)
        self._generator.failed.connect(self._generation_failed)
        self._generator.publication_failed.connect(self._publication_failed)
        self._generator.revision_failed.connect(self._revision_failed)
        self._workspaces: tuple[WorkspaceSummary, ...] = ()
        self._selected_workspace_id: UUID | None = None
        self._active_workspace_id: UUID | None = None
        self._enter_created_workspace_id: UUID | None = None
        self._agent_apis: tuple[AgentApiSummary, ...] = ()
        self._maps: tuple[MapSummary, ...] = ()
        self._history: tuple[ReplaySummary, ...] = ()
        self._pending_replay: str | None = None
        self._selected_map_id: str | None = None
        self._saved_configuration_id: str | None = None
        self._saved_configuration_draft: SimulationConfigurationDraft | None = None
        self._configuration_save_inflight: SimulationConfigurationDraft | None = None
        self._pending_run_kind: _RunKind | None = None
        self._configuration_id_for_create: str | None = None
        self._run_kind_for_create: _RunKind = "simulation"
        self._import_job_id: UUID | None = None
        self._experiment_id: UUID | None = None
        self._live_map_id: str | None = None
        self._displayed_live_map_id: str | None = None
        self._attached_source: ActiveExperimentView | None = None
        self._restart_source: ActiveExperimentView | None = None
        self._external_stepping_for_create = False
        self._experiment_workspace_id: UUID | None = None
        self._status: ExperimentStatus | None = None
        self._world: WorldState | None = None
        self._last_snapshot_recovery_time_ms: int | None = None
        self._launch_after_create = False
        self._start_after_prepare = False
        self._restart_after_stop = False
        self._replace_after_prepare = False
        self._seen_vehicle_ids: set[str] = set()
        self._active_vehicle_ids: set[str] = set()
        self._vehicle_entered_at_ms: dict[str, int] = {}
        self._completed_travel_time_total_ms = 0
        self._completed_vehicle_count = 0
        self._realtime_connected = False
        self._import_timer = QTimer(self)
        self._import_timer.setInterval(500)
        self._import_timer.timeout.connect(self._poll_import)
        rest.request_succeeded.connect(self.handle_rest_success)
        rest.request_failed.connect(self.handle_rest_failure)
        realtime.connection_changed.connect(self._handle_realtime_connection)
        realtime.envelope_received.connect(self.handle_envelope)
        realtime.protocol_error.connect(
            lambda message: self.notification.emit("error", f"实时协议错误：{message}")
        )

    @property
    def api_url(self) -> str:
        return self._rest.base_url

    @property
    def experiment_id(self) -> UUID | None:
        return self._experiment_id

    @property
    def status(self) -> ExperimentStatus | None:
        return self._status

    @property
    def active_workspace(self) -> WorkspaceSummary | None:
        return self._workspace(self._active_workspace_id)

    def initialize(self) -> None:
        # Readiness describes a prepared experiment and is expected to fail before one exists.
        # The map catalog is also needed for the workspace region preview before entry.
        self._rest.check_health()
        self._rest.list_workspaces()
        self._rest.list_maps()
        self._emit_controls()

    def search_workspaces(self, query: str) -> None:
        self._rest.list_workspaces(query.strip() or None)

    def set_scene_language(self, language: str) -> None:
        """Change studio presentation without changing its authored scene or requests."""
        self._scene_language = normalize_language(language)
        self._generator.set_language(self._scene_language)

    def _scene_text(self, zh: str, en: str) -> str:
        return text(self._scene_language, zh, en)

    def generate_scene(
        self,
        description: str,
        *,
        simulation_mode: str = "traffic",
        selected_bounds: MapSelectionBounds | None = None,
    ) -> None:
        """Generate a private preview; only confirmation adds it to the catalog."""
        if self._generation_busy:
            return
        if not description.strip() and selected_bounds is None:
            self.generation_state_changed.emit(
                False, self._scene_text("请先填写场景描述。", "Describe the scene first.")
            )
            return
        self._generation_busy = True
        self._pending_generated_map_id = None
        self._draft_task_id = None
        self._draft_preview_loaded = False
        self._published_draft_map_id = None
        self.generation_state_changed.emit(
            True,
            self._scene_text(
                "正在理解需求、生成路网与车辆计划……",
                "Interpreting your request and building the map and traffic plan…",
            ),
        )
        if selected_bounds is None:
            self._generator.generate(description.strip(), simulation_mode=simulation_mode)
        else:
            self._generator.generate(
                description.strip(),
                simulation_mode=simulation_mode,
                selected_bounds=selected_bounds,
            )

    def _scene_draft_ready(self, payload: object) -> None:
        if not isinstance(payload, dict) or not isinstance(payload.get("task_id"), str):
            self._generation_failed(
                self._scene_text(
                    "无法读取场景草稿，请重新生成。",
                    "Could not read the scene draft. Please generate it again.",
                )
            )
            return
        self._draft_task_id = payload["task_id"]
        self._generation_busy = False
        self._draft_preview_loaded = False
        self._published_draft_map_id = None
        self._pending_generated_map_id = None
        revised = self._revision_source_id is not None
        self._revision_source_id = None
        self.scene_draft_ready.emit(payload)
        if revised:
            self.revision_state_changed.emit(
                False,
                self._scene_text(
                    "场景设定已更新，发车计划已同步。",
                    "Scene settings and the departure plan have been updated.",
                ),
            )
        self.generation_state_changed.emit(
            False,
            self._scene_text(
                "预览已生成；查看地图和设定后，确认添加到场景。",
                "Preview ready. Review the map and settings, then confirm to add the scene.",
            ),
        )

    def revise_scene(self, task_id: str, revision: dict[str, object] | int) -> None:
        if self._generation_busy:
            return
        if task_id != self._draft_task_id:
            self._revision_failed(
                self._scene_text(
                    "当前草稿已变化，请查看当前预览后再修改。",
                    "The draft has changed. Review the current preview before editing.",
                )
            )
            return
        self._generation_busy = True
        self._revision_source_id = task_id
        self.revision_state_changed.emit(
            True,
            self._scene_text(
                "正在应用场景设定并更新发车计划……",
                "Applying settings and updating the departure plan…",
            ),
        )
        self._generator.revise(task_id, revision)

    def _revision_failed(self, message: str) -> None:
        self._generation_busy = False
        self._revision_source_id = None
        self.revision_state_changed.emit(False, message)

    def _scene_preview_ready(self, task_id: str, data: bytes) -> None:
        if task_id == self._draft_task_id:
            self._draft_preview_loaded = True
            self.scene_preview_ready.emit(data)

    def _scene_preview_failed(self, task_id: str, message: str) -> None:
        if task_id == self._draft_task_id:
            self._draft_preview_loaded = False
            self.scene_preview_failed.emit(message)

    def retry_scene_preview(self, task_id: str) -> None:
        if task_id == self._draft_task_id:
            self._generator.load_preview(task_id)

    def publish_scene(self, task_id: str) -> None:
        if self._generation_busy:
            return
        if task_id != self._draft_task_id or not self._draft_preview_loaded:
            self._publication_failed(
                self._scene_text(
                    "请先加载当前草稿的地图预览，再添加到场景。",
                    "Load the current map preview before adding this scene.",
                )
            )
            return
        if self._published_draft_map_id is not None:
            self.scene_published.emit(self._published_draft_map_id)
            self.refresh_maps()
            return
        self._generation_busy = True
        self.publication_state_changed.emit(
            True, self._scene_text("正在添加场景……", "Adding the scene…")
        )
        self._generator.publish(task_id)

    def _publication_failed(self, message: str) -> None:
        self._generation_busy = False
        self.publication_state_changed.emit(False, message)

    def refresh_maps(self) -> None:
        """Reload saved scenario packages without generating or starting a run."""
        self._rest.list_maps()

    def _generated_scene_published(self, map_id: str) -> None:
        self._published_draft_map_id = map_id
        self._pending_generated_map_id = map_id
        self.scene_published.emit(map_id)
        self.publication_state_changed.emit(
            True,
            self._scene_text(
                "场景已添加，正在刷新系统场景列表……", "Scene added. Refreshing the scene library…"
            ),
        )
        self._rest.list_maps()

    def _generation_failed(self, message: str) -> None:
        self._generation_busy = False
        self.generation_state_changed.emit(False, message)
        self.scene_generation_failed.emit(message)

    def _select_published_scene(self) -> None:
        map_id = self._pending_generated_map_id
        if map_id is None:
            return
        selected = next((item for item in self._maps if item.map_id == map_id), None)
        if selected is None or not selected.validated or selected.generated_scenario is None:
            self._publication_failed(
                self._scene_text(
                    f"场景 {map_id} 已保存，但系统尚未加载有效场景信息。"
                    "请检查两服务的场景目录并刷新列表。",
                    f"Scene {map_id} was saved, but has not loaded into the system. "
                    "Check both services' scene directories and refresh the list.",
                )
            )
            return
        self._pending_generated_map_id = None
        self._generation_busy = False
        self.generated_scene_selected.emit(map_id)
        self.publication_state_changed.emit(
            False,
            self._scene_text(
                "场景已添加，尚未运行。可前往仿真配置查看或启动。",
                "Scene added; no simulation has started. "
                "Open Simulation setup to review or run it.",
            ),
        )

    def select_workspace(self, workspace_id: str) -> None:
        try:
            parsed_id = UUID(workspace_id)
        except ValueError:
            self.notification.emit("error", "工作区标识无效。")
            return
        workspace = self._workspace(parsed_id)
        if workspace is None:
            self.notification.emit("error", "所选工作区已不存在或不在当前搜索结果中。")
            return
        self._selected_workspace_id = parsed_id
        self.workspace_selected_changed.emit(workspace)
        self._rest.get_workspace_overview(parsed_id)

    def create_workspace(self, name: str, description: str) -> None:
        if not name.strip():
            self.notification.emit("error", "工作区名称不能为空。")
            return
        self._rest.create_workspace(name.strip(), description.strip())

    def update_workspace(self, workspace_id: UUID, name: str, description: str) -> None:
        if not name.strip():
            self.notification.emit("error", "工作区名称不能为空。")
            return
        self._rest.update_workspace(workspace_id, name.strip(), description.strip())

    def delete_workspace(self, workspace_id: UUID) -> None:
        self._rest.delete_workspace(workspace_id)

    def enter_selected_workspace(self) -> None:
        workspace = self._workspace(self._selected_workspace_id)
        if workspace is None:
            self.notification.emit("error", "请先选择一个工作区。")
            return
        if (
            self._experiment_workspace_id is not None
            and self._experiment_workspace_id != workspace.workspace_id
        ):
            self._reset_experiment_context()
        self._active_workspace_id = workspace.workspace_id
        self.workspace_context_changed.emit(workspace)
        self._rest.list_agent_assets(workspace.workspace_id)
        self._rest.list_simulations(workspace.workspace_id)
        if not self._maps:
            self._rest.list_maps()

    def leave_workspace(self) -> None:
        self._active_workspace_id = None
        self._agent_apis = ()
        self._reset_configuration_context()
        self.agent_catalog_changed.emit(())
        self._history = ()
        self.history_catalog_changed.emit(())
        self.workspace_context_changed.emit(None)

    def load_simulation_result(self, run_id: str) -> None:
        self.cancel_pending_replay()
        if run_id not in {item.run_id for item in self._history}:
            self.notification.emit("error", "所选历史仿真记录不存在。")
            return
        self._rest.get_simulation(run_id)
        self._rest.get_simulation_network(run_id)

    def load_replay_window(self, run_id: str, from_time_ms: int = 0) -> None:
        self._pending_replay = f"simulation.replay:{run_id}:{from_time_ms}"
        self._rest.get_simulation_replay(run_id, from_time_ms)

    def cancel_pending_replay(self) -> None:
        """Ignore a late replay page after exit, rewind, or a different seek."""
        self._pending_replay = None

    def export_simulation_result(self, run_id: str, target: Path) -> None:
        self._rest.export_simulation(run_id, target)

    def select_map(self, map_id: str) -> None:
        selected = next((item for item in self._maps if item.map_id == map_id), None)
        if selected is None:
            self.notification.emit("error", "所选场景不在仿真场景列表中。")
            return
        if selected.kind not in {"sumo", "highway"}:
            self.notification.emit("error", "所选资产不是可直接运行的仿真场景。")
            return
        if not selected.validated:
            detail = "; ".join(selected.validation_errors) or "SUMO 场景配置无效"
            self.notification.emit("error", detail)
            return
        self._selected_map_id = map_id
        self.selected_map_changed.emit(map_id)
        self._rest.get_map_network(map_id)

    def preview_map_asset(self, map_id: str) -> None:
        if map_id not in {item.map_id for item in self._maps}:
            self.notification.emit("error", "所选地图资产不在目录中。")
            return
        self._rest.get_asset_map_network(map_id)

    def import_map(self, path: Path) -> None:
        if path.suffix.lower() != ".xodr":
            self.notification.emit("error", "请选择 .xodr 格式的 OpenDRIVE 地图。")
            return
        self.notification.emit("info", "正在上传并校验地图……")
        self._rest.import_map(path)

    def configure_agent_api(
        self,
        name: str,
        api_base_url: str,
        model_id: str,
        credential_env_var: str,
        description: str,
    ) -> None:
        if self._active_workspace_id is None:
            self.notification.emit("error", "请先进入工作区，再配置智能体。")
            return
        parsed = urlparse(api_base_url)
        if not name or not model_id or parsed.scheme not in {"http", "https"} or not parsed.netloc:
            self.notification.emit("error", "请填写名称、有效的 API 地址和模型 ID。")
            return
        if re.fullmatch(r"[A-Z][A-Z0-9_]*", credential_env_var) is None:
            self.notification.emit("error", "凭证环境变量必须使用大写字母、数字和下划线。")
            return
        self._rest.configure_agent_asset(
            self._active_workspace_id,
            name,
            api_base_url,
            model_id,
            credential_env_var,
            description,
        )

    def delete_agent_api(self, agent_api_id: UUID) -> None:
        if self._active_workspace_id is None:
            self.notification.emit("error", "请先进入工作区。")
            return
        self._rest.delete_agent_asset(self._active_workspace_id, agent_api_id)

    def save_configuration(self, configuration: SimulationConfigurationDraft) -> None:
        """Persist the current page configuration without starting a run."""
        self._request_configuration_save(configuration, pending_run_kind=None)

    def launch_configuration(self, configuration: SimulationConfigurationDraft) -> None:
        """Save changed values when needed, then launch a formal simulation."""
        self._save_then_launch(configuration, "simulation")

    def set_external_stepping(self, enabled: bool) -> None:
        self._external_stepping_for_create = enabled

    def test_configuration(self, configuration: SimulationConfigurationDraft) -> None:
        """Save changed values when needed, then launch an isolated test run."""
        self._save_then_launch(configuration, "test")

    def _save_then_launch(
        self,
        configuration: SimulationConfigurationDraft,
        run_kind: _RunKind,
    ) -> None:
        if not self._validate_configuration(configuration):
            return
        if (
            self._saved_configuration_id is not None
            and configuration == self._saved_configuration_draft
        ):
            self._launch_saved_configuration(self._saved_configuration_id, run_kind)
            return
        self._request_configuration_save(configuration, pending_run_kind=run_kind)

    def _request_configuration_save(
        self,
        configuration: SimulationConfigurationDraft,
        *,
        pending_run_kind: _RunKind | None,
    ) -> None:
        if self._active_workspace_id is None:
            self.notification.emit("error", "请先进入工作区，再保存仿真配置。")
            return
        if not self._validate_configuration(configuration):
            return
        self._configuration_save_inflight = configuration
        self._pending_run_kind = pending_run_kind
        self._rest.save_simulation_configuration(
            self._active_workspace_id,
            self._scenario_id,
            configuration,
        )

    def _validate_configuration(self, configuration: SimulationConfigurationDraft) -> bool:
        if not configuration.scene_name.strip():
            self.notification.emit("error", "请输入场景名称。")
            return False
        if not configuration.map_id:
            self.notification.emit("error", "请选择一份已验证的仿真场景。")
            return False
        selected = next(
            (item for item in self._maps if item.map_id == configuration.map_id),
            None,
        )
        if self._maps and (
            selected is None or selected.kind not in {"sumo", "highway"} or not selected.validated
        ):
            self.notification.emit("error", "当前地图不是可运行的仿真场景。")
            return False
        if configuration.duration_ms <= 0:
            self.notification.emit("error", "仿真时长必须大于 0。")
            return False
        levels = tuple(item.level for item in configuration.automation_demands)
        if len(set(levels)) != len(levels):
            self.notification.emit("error", "同一智驾等级只能配置一次。")
            return False
        self._selected_map_id = configuration.map_id
        return True

    def _launch_saved_configuration(
        self,
        configuration_id: str,
        run_kind: _RunKind,
    ) -> None:
        self._configuration_id_for_create = configuration_id
        self._run_kind_for_create = run_kind
        self.launch_experiment()

    def create_experiment(self, source: ActiveExperimentView | None = None) -> bool:
        if self._active_workspace_id is None:
            self.notification.emit("error", "请先进入工作区，再创建仿真实验。")
            return False
        map_id = source.map_id if source else self._selected_map_id
        if map_id is None:
            self.notification.emit("error", "请先选择一份已验证的仿真场景。")
            return False
        self._attached_source = source
        self._live_map_id = map_id
        args = (
            self._active_workspace_id,
            source.scenario_id if source and source.scenario_id else self._scenario_id,
            map_id,
            source.configuration_id if source else self._configuration_id_for_create,
            source.run_kind if source else self._run_kind_for_create,
        )
        external = source.external_stepping if source else self._external_stepping_for_create
        if external:
            self._rest.create_experiment(*args, external_stepping=True)
        else:
            self._rest.create_experiment(*args)
        return True

    def launch_experiment(self) -> None:
        """Create the configured experiment, then enter and start live monitoring."""
        self._restart_source = None
        if self._status in {ExperimentStatus.COMPLETED, ExperimentStatus.FAILED}:
            self._begin_restart()
            return
        if self._status in {
            ExperimentStatus.READY,
            ExperimentStatus.RUNNING,
            ExperimentStatus.PAUSED,
        }:
            self._restart_after_stop = self._send(
                "experiment.stop",
                {"reason": "SCENARIO_SWITCH"},
            )
            return
        if self._status is ExperimentStatus.STOPPING:
            self._restart_after_stop = True
            return
        if self._status in {ExperimentStatus.CREATED, ExperimentStatus.PREPARING}:
            self._restart_after_stop = True
            self._replace_after_prepare = True
            if self._status is ExperimentStatus.CREATED:
                self.start()
            return
        self._launch_after_create = True
        if not self.create_experiment():
            self._launch_after_create = False

    def start(self) -> None:
        if self._status is ExperimentStatus.CREATED:
            self._start_after_prepare = True
            if self._realtime_connected:
                self._send("experiment.prepare", {})
        elif self._status is ExperimentStatus.READY:
            self._send("experiment.start", {})

    def pause(self) -> None:
        self._send("experiment.pause", {})

    def resume(self) -> None:
        self._send("experiment.resume", {})

    def stop(self) -> None:
        self._restart_after_stop = False
        self._replace_after_prepare = False
        self._send("experiment.stop", {"reason": "USER_REQUEST"})

    def restart(self) -> None:
        self._restart_source = self._attached_source
        if self._status in {ExperimentStatus.RUNNING, ExperimentStatus.PAUSED}:
            self._restart_after_stop = self._send(
                "experiment.stop",
                {"reason": "USER_RESTART"},
            )
            return
        if self._status in {ExperimentStatus.COMPLETED, ExperimentStatus.FAILED}:
            self._begin_restart()
            return
        self.notification.emit("warning", "当前实验状态不支持重新开始。")

    def set_speed(self, multiplier: float) -> None:
        self._send("experiment.speed.set", {"multiplier": multiplier})

    def attach_experiment(self, row: ActiveExperimentView) -> None:
        """Resume monitoring an existing ID without recreating, starting or advancing it."""
        if self._active_workspace_id != row.workspace_id or not row.map_id:
            self.notification.emit("error", "实验不属于当前工作区或缺少场景，无法接回。")
            return
        # A previous scene's in-flight save must not relaunch and stop this attachment.
        self._pending_run_kind = None
        self._reset_experiment_context()
        self._attached_source = row
        self._live_map_id = row.map_id
        self._set_experiment(row)
        self.monitor_requested.emit()

    def apply_experiment_update(self, view: ExperimentView) -> None:
        """Reflect only the selected ID's REST commands in the live controls."""
        if view.workspace_id != self._active_workspace_id:
            return
        if view.experiment_id == self._experiment_id:
            if view.status != self._status:
                self._set_status(view.status)
                self.simulation_time_changed.emit(view.simulation_time_ms)
        elif view.status in {ExperimentStatus.COMPLETED, ExperimentStatus.FAILED}:
            self._rest.list_simulations(view.workspace_id)

    def check_runtime_directory(self, rows: object) -> None:
        """Drop a stale desktop connection after a backend restart, never on a failed poll."""
        if not isinstance(rows, tuple) or self._status not in {
            ExperimentStatus.RUNNING,
            ExperimentStatus.PAUSED,
            ExperimentStatus.READY,
        }:
            return
        row = next((item for item in rows if item.experiment_id == self._experiment_id), None)
        if row is not None:
            if row.status != self._status:
                self.apply_experiment_update(row)
            return
        if self._realtime_connected:
            return
        self._reset_experiment_context()

    def handle_rest_success(self, operation: str, payload: object) -> None:
        if operation == "health":
            self.connection_changed.emit("API_CONNECTED")
        elif operation == "workspaces.list":
            self._workspaces = tuple(
                WorkspaceSummary.model_validate(item) for item in _items(payload)
            )
            self.workspace_catalog_changed.emit(self._workspaces)
            selected = self._workspace(self._selected_workspace_id)
            if selected is None:
                selected = self._workspaces[0] if self._workspaces else None
                self._selected_workspace_id = (
                    selected.workspace_id if selected is not None else None
                )
            self.workspace_selected_changed.emit(selected)
            if selected is not None:
                self._rest.get_workspace_overview(selected.workspace_id)
                if self._enter_created_workspace_id == selected.workspace_id:
                    self._enter_created_workspace_id = None
                    self.enter_selected_workspace()
            else:
                self.workspace_overview_changed.emit(None)
        elif operation == "workspace.create":
            workspace = WorkspaceSummary.model_validate(payload)
            self._selected_workspace_id = workspace.workspace_id
            self._enter_created_workspace_id = workspace.workspace_id
            self._rest.list_workspaces()
        elif operation.startswith("workspace.update:"):
            workspace = WorkspaceSummary.model_validate(payload)
            self._selected_workspace_id = workspace.workspace_id
            self.notification.emit("success", "工作区信息已更新。")
            self._rest.list_workspaces()
        elif operation.startswith("workspace.delete:"):
            deleted_id = UUID(operation.removeprefix("workspace.delete:"))
            if self._selected_workspace_id == deleted_id:
                self._selected_workspace_id = None
            if self._active_workspace_id == deleted_id:
                self._active_workspace_id = None
                self.workspace_context_changed.emit(None)
            self.notification.emit("success", "工作区已删除。")
            self._rest.list_workspaces()
        elif operation.startswith("workspace.overview:"):
            overview = WorkspaceOverview.model_validate(payload)
            if overview.workspace_id == self._selected_workspace_id:
                self.workspace_overview_changed.emit(overview)
        elif operation.startswith("agent-assets.list:"):
            workspace_id = UUID(operation.removeprefix("agent-assets.list:"))
            if workspace_id == self._active_workspace_id:
                self._agent_apis = tuple(
                    AgentApiSummary.model_validate(item) for item in _items(payload)
                )
                self.agent_catalog_changed.emit(self._agent_apis)
        elif operation.startswith("agent-assets.create:"):
            workspace_id = UUID(operation.removeprefix("agent-assets.create:"))
            self.notification.emit("success", "智能体 API 已添加。")
            if workspace_id == self._active_workspace_id:
                self._rest.list_agent_assets(workspace_id)
        elif operation.startswith("agent-assets.delete:"):
            _, workspace_id_text, _ = operation.split(":", maxsplit=2)
            workspace_id = UUID(workspace_id_text)
            self.notification.emit("success", "智能体 API 已删除。")
            if workspace_id == self._active_workspace_id:
                self._rest.list_agent_assets(workspace_id)
        elif operation == "ready":
            readiness = ReadinessResponse.model_validate(payload)
            if not readiness.ready:
                self.notification.emit("warning", "后端尚未就绪，请检查组件状态。")
            self.component_health_changed.emit(readiness.components)
        elif operation == "maps.list":
            self._maps = tuple(MapSummary.model_validate(item) for item in _items(payload))
            self.map_catalog_changed.emit(self._maps)
            self._select_published_scene()
            for item in self._maps:
                if item.manifest_available:
                    self._rest.get_map_manifest(item.map_id)
            if self._selected_map_id is None:
                first_valid = next(
                    (
                        item
                        for item in self._maps
                        if item.kind in {"sumo", "highway"} and item.validated
                    ),
                    None,
                )
                if first_valid is not None:
                    self.select_map(first_valid.map_id)
        elif operation == "simulations.list":
            self._history = tuple(ReplaySummary.model_validate(item) for item in _items(payload))
            self.history_catalog_changed.emit(self._history)
        elif operation.startswith("simulation.get:"):
            record = ReplayRecord.model_validate(payload)
            self.replay_record_changed.emit(record)
        elif operation.startswith("simulation.network:"):
            run_id = operation.removeprefix("simulation.network:")
            self.replay_network_changed.emit(run_id, payload)
        elif operation.startswith("simulation.replay:"):
            if self._pending_replay != operation:
                return
            self._pending_replay = None
            window = ReplayWindow.model_validate(payload)
            if window.run_id == operation.split(":")[1]:
                self.replay_window_changed.emit(window)
        elif operation.startswith("simulation.export:"):
            self.notification.emit("success", f"结果已导出到：{Path(str(payload)).name}")
        elif operation.startswith("map.manifest:"):
            map_id = operation.removeprefix("map.manifest:")
            manifest = MapManifest.model_validate(payload)
            if manifest.map_id != map_id:
                raise ValueError("map manifest id does not match the requested asset")
            self.map_manifest_changed.emit(map_id, manifest)
        elif operation.startswith("asset.map.network:"):
            map_id = operation.removeprefix("asset.map.network:")
            self.asset_network_changed.emit(map_id, payload)
        elif operation.startswith("map.network:"):
            map_id = operation.removeprefix("map.network:")
            if map_id == self._selected_map_id:
                self.network_changed.emit(payload)
            if map_id == (self._live_map_id or self._selected_map_id):
                self._displayed_live_map_id = map_id
                self.live_network_changed.emit(payload)
        elif operation == "map.import.submit" or operation.startswith("map.import:"):
            self._handle_import_job(MapImportJob.model_validate(payload))
        elif operation == "simulation-configuration.save":
            saved = SimulationConfigurationView.model_validate(payload)
            draft = self._configuration_save_inflight
            pending_run_kind = self._pending_run_kind
            self._configuration_save_inflight = None
            self._pending_run_kind = None
            if draft is None or saved.map_id != draft.map_id:
                self.notification.emit("error", "服务器返回的配置与当前场景不匹配。")
                return
            self._saved_configuration_id = saved.configuration_id
            self._saved_configuration_draft = draft
            self.notification.emit("success", "配置已保存。")
            if pending_run_kind is not None:
                self._launch_saved_configuration(saved.configuration_id, pending_run_kind)
        elif operation == "experiment.create":
            self._set_experiment(ExperimentView.model_validate(payload))
            if self._launch_after_create:
                self._launch_after_create = False
                self.monitor_requested.emit()
                self.start()
        elif operation.startswith("experiment.get:"):
            self._set_experiment(ExperimentView.model_validate(payload))

    def handle_rest_failure(self, operation: str, message: str) -> None:
        if operation == "maps.list" and self._pending_generated_map_id is not None:
            self._publication_failed(
                self._scene_text(
                    "场景已保存，但刷新系统列表失败：",
                    "Scene saved, but the library could not refresh: ",
                )
                + message
                + self._scene_text("。可稍后刷新列表。", ". Please refresh it later.")
            )
        if operation.startswith("map.import"):
            self._import_timer.stop()
        if operation == "experiment.create":
            self._launch_after_create = False
            self._live_map_id = None
            self._attached_source = None
        if operation == "simulation-configuration.save":
            self._configuration_save_inflight = None
            self._pending_run_kind = None
        self.notification.emit("error", f"操作失败：{message}")

    def handle_envelope(self, payload: object) -> None:
        try:
            envelope = Envelope.model_validate(payload)
            if self._world is None:
                return
            if envelope.experiment_id != self._world.experiment_id:
                # A closing WebSocket can still deliver buffered messages. They belong to the
                # previous experiment and must not poison the newly selected run.
                return
            update = self._world.apply(envelope)
            self.simulation_time_changed.emit(self._world.simulation_time_ms)
            if update.sequence_gap is not None:
                last_recovery_ms = self._last_snapshot_recovery_time_ms
                if (
                    last_recovery_ms is None
                    or self._world.simulation_time_ms - last_recovery_ms
                    >= _SNAPSHOT_RECOVERY_INTERVAL_MS
                ):
                    self._last_snapshot_recovery_time_ms = self._world.simulation_time_ms
                    self._realtime.request_snapshot()
            if update.vehicles_changed:
                vehicles = tuple(self._world.vehicles.values())
                self._update_live_metrics(
                    vehicles,
                    self._world.simulation_time_ms,
                )
                self.vehicles_changed.emit(vehicles)
            if update.collisions_changed:
                self.collisions_changed.emit(tuple(sorted(self._world.collision_vehicle_ids)))
            if update.traffic_lights_changed:
                self.traffic_lights_changed.emit(tuple(self._world.traffic_lights.values()))
            if update.health_changed:
                self.component_health_changed.emit(tuple(self._world.components.values()))
            if update.status_changed and self._world.status is not None:
                self._set_status(self._world.status)
            if envelope.type == "command.rejected":
                self._restart_after_stop = False
                self._replace_after_prepare = False
                message = (
                    envelope.payload.get("message") if isinstance(envelope.payload, dict) else None
                )
                if message == CAPACITY_MESSAGE and self._active_workspace_id is not None:
                    self.capacity_conflict.emit()
                else:
                    self.notification.emit("error", str(message or "命令被后端拒绝。"))
            elif envelope.type == "error":
                self.notification.emit("error", "后端报告实时协议错误。")
        except (ValueError, TypeError) as error:
            self.notification.emit("error", f"无法处理实时消息：{error}")

    def _set_experiment(self, view: ExperimentView) -> None:
        if self._active_workspace_id != view.workspace_id:
            self.notification.emit("error", "实验不属于当前工作区，已拒绝加载。")
            return
        self._experiment_id = view.experiment_id
        self.experiment_id_changed.emit(str(view.experiment_id))
        self._experiment_workspace_id = view.workspace_id
        self._world = WorldState(view.experiment_id, simulation_time_ms=view.simulation_time_ms)
        self._last_snapshot_recovery_time_ms = None
        self._reset_live_metrics()
        self._set_status(view.status)
        self.simulation_time_changed.emit(view.simulation_time_ms)
        if self._live_map_id and self._displayed_live_map_id != self._live_map_id:
            self._rest.get_map_network(self._live_map_id)
        self._realtime.connect_to_experiment(view.experiment_id)

    def _set_status(self, status: ExperimentStatus) -> None:
        self._status = status
        self.experiment_status_changed.emit(status.value)
        self._emit_controls()
        if status is ExperimentStatus.READY and self._replace_after_prepare:
            self._replace_after_prepare = False
            self._start_after_prepare = False
            self._restart_after_stop = self._send("experiment.stop", {"reason": "SCENARIO_SWITCH"})
        elif status is ExperimentStatus.READY and self._start_after_prepare:
            self._start_after_prepare = False
            self._send("experiment.start", {})
        if (
            status in {ExperimentStatus.COMPLETED, ExperimentStatus.FAILED}
            and self._restart_after_stop
        ):
            self._begin_restart()
        if (
            status in {ExperimentStatus.COMPLETED, ExperimentStatus.FAILED}
            and self._active_workspace_id is not None
        ):
            self._rest.list_simulations(self._active_workspace_id)

    def _begin_restart(self) -> None:
        self._restart_after_stop = False
        self._replace_after_prepare = False
        source = self._restart_source
        self._reset_experiment_context()
        self._launch_after_create = True
        if not self.create_experiment(source):
            self._launch_after_create = False

    def _reset_configuration_context(self) -> None:
        self._saved_configuration_id = None
        self._saved_configuration_draft = None
        self._configuration_save_inflight = None
        self._pending_run_kind = None
        self._configuration_id_for_create = None
        self._run_kind_for_create = "simulation"

    def _update_live_metrics(
        self,
        vehicles: tuple[Vehicle, ...],
        simulation_time_ms: int,
    ) -> None:
        current_ids = {vehicle.vehicle_id for vehicle in vehicles}
        self._seen_vehicle_ids.update(current_ids)
        for vehicle in vehicles:
            self._vehicle_entered_at_ms.setdefault(
                vehicle.vehicle_id,
                min(vehicle.simulation_time_ms, simulation_time_ms),
            )
        for vehicle_id in self._active_vehicle_ids - current_ids:
            entered_at_ms = self._vehicle_entered_at_ms.pop(vehicle_id, None)
            if entered_at_ms is None:
                continue
            self._completed_travel_time_total_ms += max(
                0,
                simulation_time_ms - entered_at_ms,
            )
            self._completed_vehicle_count += 1
        self._active_vehicle_ids = current_ids
        average_speed_mps = (
            sum(vehicle.speed_mps for vehicle in vehicles) / len(vehicles) if vehicles else 0.0
        )
        average_travel_time_ms = (
            self._completed_travel_time_total_ms / self._completed_vehicle_count
            if self._completed_vehicle_count
            else None
        )
        level_speed_samples: dict[str, list[float]] = {level: [] for level in _AUTOMATION_LEVELS}
        for vehicle in vehicles:
            if vehicle.automation_level in level_speed_samples:
                level_speed_samples[vehicle.automation_level].append(vehicle.speed_mps)
        level_average_speed_mps = tuple(
            (
                level,
                sum(level_speed_samples[level]) / len(level_speed_samples[level])
                if level_speed_samples[level]
                else 0.0,
            )
            for level in _AUTOMATION_LEVELS
        )
        self.live_metrics_changed.emit(
            LiveMetrics(
                current_vehicle_count=len(vehicles),
                total_vehicle_count=len(self._seen_vehicle_ids),
                average_speed_mps=average_speed_mps,
                average_travel_time_ms=average_travel_time_ms,
                level_average_speed_mps=level_average_speed_mps,
                level_vehicle_counts=tuple(
                    (level, len(level_speed_samples[level])) for level in _AUTOMATION_LEVELS
                ),
            )
        )

    def _reset_live_metrics(self) -> None:
        self._seen_vehicle_ids.clear()
        self._active_vehicle_ids.clear()
        self._vehicle_entered_at_ms.clear()
        self._completed_travel_time_total_ms = 0
        self._completed_vehicle_count = 0
        self.live_metrics_changed.emit(
            LiveMetrics(
                current_vehicle_count=0,
                total_vehicle_count=0,
                average_speed_mps=0.0,
                average_travel_time_ms=None,
                level_average_speed_mps=tuple((level, 0.0) for level in _AUTOMATION_LEVELS),
                level_vehicle_counts=tuple((level, 0) for level in _AUTOMATION_LEVELS),
            )
        )

    def _send(self, command: str, payload: dict[str, object]) -> bool:
        if self._experiment_id is None:
            self.notification.emit("error", "请先创建实验。")
            return False
        try:
            self._realtime.send_command(command, payload)
        except RuntimeError as error:
            self.notification.emit("error", f"命令发送失败：{error}")
            return False
        return True

    def _handle_realtime_connection(self, status: str) -> None:
        self._realtime_connected = status == "CONNECTED"
        self.connection_changed.emit(status)
        if (
            self._realtime_connected
            and self._start_after_prepare
            and self._status is ExperimentStatus.CREATED
        ):
            self._send("experiment.prepare", {})

    def _handle_import_job(self, job: MapImportJob) -> None:
        self._import_job_id = job.job_id
        if job.status in {"PENDING", "RUNNING"}:
            self._import_timer.start()
            return
        self._import_timer.stop()
        if job.status == "FAILED":
            detail = "; ".join(job.errors) or "地图校验失败"
            self.notification.emit("error", detail)
            return
        self.notification.emit("success", "地图编译和校验已完成。")
        self._rest.list_maps()

    def _poll_import(self) -> None:
        if self._import_job_id is not None:
            self._rest.get_import_job(self._import_job_id)

    def _emit_controls(self) -> None:
        self.control_availability_changed.emit(ControlAvailability.for_status(self._status))

    def _reset_experiment_context(self) -> None:
        self._realtime.close()
        self._realtime_connected = False
        self._experiment_id = None
        self._attached_source = None
        self._restart_source = None
        self._live_map_id = None
        self.experiment_id_changed.emit("")
        self._experiment_workspace_id = None
        self._status = None
        self._world = None
        self._last_snapshot_recovery_time_ms = None
        self._launch_after_create = False
        self._start_after_prepare = False
        self._restart_after_stop = False
        self._replace_after_prepare = False
        self.experiment_status_changed.emit("NOT_CREATED")
        self.simulation_time_changed.emit(0)
        self.vehicles_changed.emit(())
        self.collisions_changed.emit(())
        self.traffic_lights_changed.emit(())
        self._reset_live_metrics()
        self._emit_controls()

    def _workspace(self, workspace_id: UUID | None) -> WorkspaceSummary | None:
        if workspace_id is None:
            return None
        return next(
            (item for item in self._workspaces if item.workspace_id == workspace_id),
            None,
        )


def _items(payload: object) -> list[object]:
    if not isinstance(payload, list):
        raise ValueError("REST response must be an array")
    return payload
