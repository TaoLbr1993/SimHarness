"""Read a single simulation archive with no live-session polling."""

from uuid import UUID, uuid4

from pydantic import ValidationError
from PySide6.QtCore import QObject, Signal

from ui.api_client.decision_archive import DecisionArchiveClient
from ui.models.agent_decision import DecisionPage, DecisionRecord
from ui.models.decision_archive import ArchiveFilters, DecisionArchiveSessions


class DecisionArchiveViewModel(QObject):
    sessions_changed = Signal(object)
    page_changed = Signal(object)
    detail_changed = Signal(object, object)
    loading = Signal(str)
    error = Signal(str)

    def __init__(self, client: DecisionArchiveClient, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._client = client
        client.setParent(self)
        self._operation: str | None = None
        self._index: DecisionArchiveSessions | None = None
        self._session_id: UUID | None = None
        self._page: DecisionPage | None = None
        self._filters = ArchiveFilters()
        self._record_id: int | None = None
        self.offset = 0
        client.request_succeeded.connect(self._success)
        client.request_failed.connect(self._failure)

    def close(self) -> None:
        self._operation = None
        self._client.cancel()

    def _begin(self, kind: str) -> str:
        operation = f"{kind}:{uuid4()}"
        self._operation = operation
        self.loading.emit(kind)
        return operation

    def refresh(self, offset: int = 0) -> None:
        self.offset = offset
        self._index = None
        self._session_id = None
        self._page = None
        self._client.sessions(self._begin("sessions"), offset)

    def select_session(self, session_id: UUID, filters: ArchiveFilters | None = None) -> None:
        if self._index and any(item.session_id == session_id for item in self._index.items):
            self._session_id = session_id
            self.apply(filters or ArchiveFilters())

    def apply(self, filters: ArchiveFilters) -> None:
        self._filters = filters
        self.page_changed.emit(None)
        self.load_page(None)

    def load_page(self, before_id: int | None) -> None:
        if self._session_id is not None:
            self._page = None
            self._client.decisions(self._begin("page"), self._session_id, self._filters, before_id)

    def load_detail(self, session_id: UUID, record_id: int) -> None:
        if self._page is None or session_id != self._session_id:
            return
        if any(item.record_id == record_id for item in self._page.items):
            self._record_id = record_id
            self._client.record(self._begin("detail"), session_id, record_id)

    def _success(self, operation: str, payload: object) -> None:
        if operation != self._operation:
            return
        self._operation = None
        try:
            if operation.startswith("sessions:"):
                index = DecisionArchiveSessions.model_validate(payload)
                target = self._client.target
                if (
                    index.run_id != target.run_id
                    or index.experiment_id != target.experiment_id
                    or index.workspace_id != target.workspace_id
                ):
                    self.error.emit("scope")
                    return
                self._index = index
                self.sessions_changed.emit(index)
            elif operation.startswith("page:"):
                page = DecisionPage.model_validate(payload)
                if page.session_id != self._session_id:
                    self.error.emit("scope")
                    return
                self._page = page
                self.page_changed.emit(page)
            else:
                record = DecisionRecord.model_validate(payload)
                if record.record_id == self._record_id:
                    self.detail_changed.emit(self._session_id, record)
                else:
                    self.error.emit("scope")
        except ValidationError:
            self.error.emit("format")

    def _failure(self, operation: str, message: str) -> None:
        if self._operation == operation:
            self._operation = None
            self.error.emit(operation.partition(":")[0])
