"""Asynchronous, run-scoped GET requests for the decision archive."""

from urllib.parse import quote, urlencode
from uuid import UUID

from PySide6.QtNetwork import QNetworkReply, QNetworkRequest

from ui.api_client.rest_client import RestApiClient
from ui.models.decision_archive import ArchiveFilters, ArchiveTarget


class DecisionArchiveClient(RestApiClient):
    def __init__(self, base_url: str, target: ArchiveTarget) -> None:
        super().__init__(base_url)
        self.target = target
        self._prefix = f"/api/v1/simulations/{target.run_id}/agent-sessions"
        self._pending: QNetworkReply | None = None

    def _url_for(self, suffix: str, **filters: str | int | None) -> str:
        params = {"workspace_id": str(self.target.workspace_id)}
        params.update({name: str(value) for name, value in filters.items() if value is not None})
        # A literal '+' in a group name must survive query-form decoding intact.
        return f"{self._prefix}{suffix}?{urlencode(params, quote_via=quote)}"

    def _fetch(self, operation: str, url: str) -> None:
        self.cancel()
        request = QNetworkRequest(self._url(url))
        request.setTransferTimeout(30_000)
        reply = self._network.get(request)
        self._pending = reply
        reply.finished.connect(lambda: self._done(reply))
        self._watch(operation, reply)

    def _done(self, reply: QNetworkReply) -> None:
        if self._pending is reply:
            self._pending = None

    def cancel(self) -> None:
        if self._pending is not None:
            self._pending.abort()

    def sessions(self, operation: str, offset: int) -> None:
        self._fetch(operation, self._url_for("", offset=offset, limit=20))

    def decisions(
        self, operation: str, session_id: UUID, filters: ArchiveFilters, before_id: int | None
    ) -> None:
        url = self._url_for(
            f"/{session_id}/decisions",
            group_name=filters.group_name,
            at_ms=filters.at_ms,
            at_sequence=filters.at_sequence,
            before_id=before_id,
            limit=20,
        )
        self._fetch(operation, url)

    def record(self, operation: str, session_id: UUID, record_id: int) -> None:
        self._fetch(operation, self._url_for(f"/{session_id}/decisions/{record_id}"))
