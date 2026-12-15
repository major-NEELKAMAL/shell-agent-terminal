"""Talks to the Shell Agent backend on the VPS."""

import httpx

from . import __version__


class BackendError(Exception):
    pass


def _error_text(r: httpx.Response) -> str:
    """One short line for a failed request. The server's own message when it sent one;
    never a web page (Cloudflare, in front of the server, answers with HTML)."""
    try:
        detail = r.json().get("detail")
    except ValueError:
        detail = None
    if isinstance(detail, str) and detail:
        return f"{r.status_code}: {detail}"
    if r.status_code in (408, 504, 522, 524):
        return (f"{r.status_code}: The server took too long to answer (more than 100 seconds). "
                "The model may be slow or busy: try again, or switch with /provider.")
    if r.status_code in (502, 503, 520, 521, 523, 530):
        return f"{r.status_code}: The Shell Agent server is not reachable right now (it may be restarting). Try again in a minute."
    return f"{r.status_code}: The server sent an unexpected answer. Try again in a minute."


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
        self.model: str = ""

    def _post(self, path: str, body: dict) -> dict:
        try:
            r = self.http.post(path, json=body)
        except httpx.HTTPError as e:
            raise BackendError(f"Cannot reach the backend: {e}") from e
        if r.status_code >= 400:
            raise BackendError(_error_text(r))
        return r.json()

    def _get(self, path: str, params: dict | None = None) -> dict:
        try:
            r = self.http.get(path, params=params)
        except httpx.HTTPError as e:
            raise BackendError(f"Cannot reach the backend: {e}") from e
        if r.status_code >= 400:
            raise BackendError(_error_text(r))
        return r.json()

    def history(self, limit: int = 15) -> list[dict]:
        return self._get("/v1/history", {"limit": limit}).get("requests", [])

    def history_detail(self, request_id: int) -> dict:
        return self._get(f"/v1/history/{request_id}")

    def providers(self) -> list[str]:
        """The LLMs this server has set up (local, claude, gemini, ...)."""
        return self._get("/v1/providers").get("providers", [])

    def models(self, provider: str) -> tuple[str, list[str]]:
        """(default model, all models) of one provider on this server."""
        data = self._get(f"/v1/providers/{provider}/models")
        return data.get("default", ""), data.get("models", [])

    def new_session(self, provider: str | None, context: dict, model: str | None = None) -> None:
        if self.session_id:
            self.end_session()
        body = {"provider": provider, "context": context}
        if model:
            body["model"] = model
        data = self._post("/v1/sessions", body)
        self.session_id, self.provider = data["session_id"], data["provider"]
        self.model = data.get("model", "")      # older servers don't say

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
