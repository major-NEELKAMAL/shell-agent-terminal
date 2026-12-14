"""Talks to the Shell Agent backend on the VPS."""

import httpx

from . import __version__


class BackendError(Exception):
    pass


class Backend:
    def __init__(self, url: str, token: str, timeout: float = 600) -> None:
        self.http = httpx.Client(
            base_url=url.rstrip("/"),
            # The server tells older apps about a newer version (see the update notice).
            headers={"Authorization": f"Bearer {token}", "X-Shell-Agent-Version": __version__},
            timeout=timeout,
        )
        self.session_id: str | None = None
        self.provider: str | None = None

    def _post(self, path: str, body: dict) -> dict:
        try:
            r = self.http.post(path, json=body)
        except httpx.HTTPError as e:
            raise BackendError(f"Cannot reach the backend: {e}") from e
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail", r.text)
            except ValueError:
                detail = r.text
            raise BackendError(f"{r.status_code}: {detail}")
        return r.json()

    def _get(self, path: str, params: dict | None = None) -> dict:
        try:
            r = self.http.get(path, params=params)
        except httpx.HTTPError as e:
            raise BackendError(f"Cannot reach the backend: {e}") from e
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail", r.text)
            except ValueError:
                detail = r.text
            raise BackendError(f"{r.status_code}: {detail}")
        return r.json()

    def history(self, limit: int = 15) -> list[dict]:
        return self._get("/v1/history", {"limit": limit}).get("requests", [])

    def history_detail(self, request_id: int) -> dict:
        return self._get(f"/v1/history/{request_id}")

    def new_session(self, provider: str | None, context: dict) -> None:
        if self.session_id:
            self.end_session()
        data = self._post("/v1/sessions", {"provider": provider, "context": context})
        self.session_id, self.provider = data["session_id"], data["provider"]

    def send_message(self, text: str) -> dict:
        return self._post(f"/v1/sessions/{self.session_id}/messages", {"text": text})

    def send_result(self, result: dict) -> dict:
        return self._post(f"/v1/sessions/{self.session_id}/results", result)

    def end_session(self) -> None:
        if self.session_id:
            try:
                self.http.delete(f"/v1/sessions/{self.session_id}")
            except httpx.HTTPError:
                pass
            self.session_id = None
