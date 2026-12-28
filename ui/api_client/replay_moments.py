"""One cancellable asynchronous request per replay scan."""

from urllib.parse import quote, urlencode

from PySide6.QtNetwork import QNetworkReply, QNetworkRequest

from ui.api_client.rest_client import RestApiClient
from ui.models.decision_archive import ArchiveTarget
from ui.models.replay_moments import MomentCriteria


class ReplayMomentClient(RestApiClient):
    def __init__(self, base_url: str, target: ArchiveTarget) -> None:
        super().__init__(base_url)
        self.target = target
        self._reply: QNetworkReply | None = None

    def scan(self, operation: str, criteria: MomentCriteria) -> None:
        self.cancel()
        params = criteria.model_dump(mode="json", exclude_none=True)
        params["workspace_id"] = str(self.target.workspace_id)
        url = f"/api/v1/simulations/{self.target.run_id}/moments?" + urlencode(
            params, quote_via=quote
        )
        self._fetch(operation, url)

    def _fetch(self, operation: str, url: str) -> None:
        request = QNetworkRequest(self._url(url))
        request.setTransferTimeout(120_000)
        reply = self._network.get(request)
        self._reply = reply
        reply.finished.connect(lambda: self._done(reply))
        self._watch(operation, reply)

    def _done(self, reply: QNetworkReply) -> None:
        if self._reply is reply:
            self._reply = None

    def cancel(self) -> None:
        if self._reply is not None:
            self._reply.abort()
