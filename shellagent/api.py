"""Talks to the Shell Agent backend on the VPS."""

import json

from urllib.parse import urlsplit

import httpx

from . import __version__


# The server calls its own model "local"; the app shows it as "shell-agent-provider", so nobody
# takes it for a model on their own PC (or for this app). Only this file knows "local".
SHELL_AGENT = "shell-agent-provider"


def shown_name(provider: str | None) -> str | None:
    return SHELL_AGENT if provider == "local" else provider


def server_name(provider: str | None) -> str | None:
    """What the server calls a provider; "local" (older saved choices, --provider local) still works."""
    if provider and provider.strip().lower() in (SHELL_AGENT, "shell-agent", "local"):
        return "local"
    return provider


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
        self.host = urlsplit(url).netloc or url     # e.g. api.astelverse.com or 127.0.0.1:8000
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
        """The LLMs this server has set up (shell-agent-provider, claude, gemini, ...)."""
        return [shown_name(p) for p in self._get("/v1/providers").get("providers", [])]

    def models(self, provider: str) -> tuple[str, list[str]]:
        """(default model, all models) of one provider on this server."""
        data = self._get(f"/v1/providers/{server_name(provider)}/models")
        return data.get("default", ""), data.get("models", [])

    def new_session(self, provider: str | None, context: dict, model: str | None = None) -> None:
        if self.session_id:
            self.end_session()
        body = {"provider": server_name(provider), "context": context}
        if model:
            body["model"] = model
        data = self._post("/v1/sessions", body)
        self.session_id, self.provider = data["session_id"], shown_name(data["provider"])
        self.model = data.get("model", "")      # older servers don't say

    def _post_streamed(self, path: str, body: dict) -> dict:
        """POST that asks the server to stream (?stream=1): it sends a "wait" line every few
        seconds while the model works, then the answer. Cloudflare, in front of the server,
        cuts a request that sends nothing for 100 seconds; a stream keeps it alive, so
        slow models can take longer. A server that doesn't stream answers in one piece."""
        try:
            with self.http.stream("POST", path, json=body, params={"stream": "1"}) as r:
                if r.status_code >= 400:
                    r.read()
                    raise BackendError(_error_text(r))
                if "ndjson" not in r.headers.get("content-type", ""):
                    r.read()
                    return r.json()
                for line in r.iter_lines():
                    if not line.strip():
                        continue
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        continue
                    if msg.get("type") == "step":
                        return msg["step"]
                    if msg.get("type") == "error":
                        raise BackendError(f"{msg.get('status', 500)}: {msg.get('detail', 'The server had an error.')}")
        except httpx.HTTPError as e:
            raise BackendError(f"Cannot reach the backend: {e}") from e
        raise BackendError("The connection to the server ended before the answer came. Please try again.")

    def send_message(self, text: str, files: list[dict] | None = None) -> dict:
        body: dict = {"text": text}
        if files:
            body["files"] = files     # servers older than 1.8.0 ignore them
        return self._post_streamed(f"/v1/sessions/{self.session_id}/messages", body)

    def send_result(self, result: dict) -> dict:
        return self._post_streamed(f"/v1/sessions/{self.session_id}/results", result)

    def end_session(self) -> None:
        if self.session_id:
            try:
                self.http.delete(f"/v1/sessions/{self.session_id}")
            except httpx.HTTPError:
                pass
            self.session_id = None
