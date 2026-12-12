"""A runner's line to the controller. From repo-guard 568ca0f (runner/client.py)."""

from __future__ import annotations

import ssl

import httpx

from quality_guard import __version__
from quality_guard.wire import Completion, Order


class ServerError(Exception):
    """The controller could not be reached or refused the runner."""


class RefusedError(ServerError):
    """The controller answered, and did not take what the runner sent."""


def error_detail(response: httpx.Response) -> str:
    """The controller's reason, if it gave one, kept short."""
    try:
        detail = response.json().get("detail", "")
    except (ValueError, AttributeError):
        return ""
    return detail[:200] if isinstance(detail, str) else ""


class ServerClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        ca_pem: str = "",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        verify: ssl.SSLContext | bool = True
        if ca_pem:
            verify = ssl.create_default_context(cadata=ca_pem)
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/") + "/runner/v1/",
            headers={
                "Authorization": f"Bearer {token}",
                "User-Agent": f"quality-guard/{__version__}",
            },
            verify=verify,
            transport=transport,
            timeout=httpx.Timeout(60.0, connect=10.0),
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _post(self, path: str, body: object) -> httpx.Response:
        try:
            response = await self._client.post(path, json=body)
        except httpx.HTTPError as error:
            raise ServerError(f"the controller did not answer: {error}") from error
        if response.status_code == httpx.codes.UNAUTHORIZED:
            raise ServerError("the controller does not accept this runner's token")
        return response

    async def claim(self) -> Order | None:
        response = await self._post("claim", {"version": __version__})
        if response.status_code == httpx.codes.NO_CONTENT:
            return None
        if response.status_code != httpx.codes.OK:
            raise ServerError(f"the controller answered {response.status_code} to a claim")
        return Order.model_validate(response.json())

    async def log(self, run_id: int, text: str) -> None:
        """Sends log lines; an empty text only tells the controller the run is alive."""
        await self._post(f"runs/{run_id}/log", {"text": text})

    async def complete(self, run_id: int, completion: Completion) -> None:
        response = await self._post(f"runs/{run_id}/complete", completion.model_dump(mode="json"))
        if response.status_code not in (httpx.codes.NO_CONTENT, httpx.codes.CONFLICT):
            detail = error_detail(response)
            raise RefusedError(
                f"the controller refused the result: {response.status_code}"
                + (f" {detail}" if detail else "")
            )
