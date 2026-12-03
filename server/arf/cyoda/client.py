"""A small HTTP client for a cyoda-go instance, acting as one M2M client.

It obtains a `client_credentials` token, renews it shortly before it expires
and once more when a call answers 401. The client secret travels only in the
Basic header of the token request and the token only in the Bearer header.
Requests never go through a proxy. One client may be used from several
threads.
"""
from __future__ import annotations

import base64
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

MODEL_VERSION = 1

_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class CyodaError(Exception):
    """cyoda-go refused or failed a request. `status` is the HTTP status, or 0
    when the instance could not be reached; `body` is what it answered."""

    def __init__(self, status: int, body: str) -> None:
        super().__init__(f"cyoda answered {status}: {body}")
        self.status = status
        self.body = body

    @property
    def code(self) -> str | None:
        """The error code cyoda-go names in the problem body, if any."""
        try:
            return json.loads(self.body)["properties"]["errorCode"]
        except (ValueError, KeyError, TypeError):
            return None


def http(method: str, url: str, data: bytes | None = None,
         headers: dict[str, str] | None = None, timeout: float = 60) -> tuple[int, bytes]:
    """One HTTP exchange. Returns the status and body, whatever the status."""
    request = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with _opener.open(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        with exc:
            return exc.code, exc.read()
    except (urllib.error.URLError, OSError) as exc:
        raise CyodaError(0, str(exc)) from exc


def _quote(segment: str) -> str:
    return urllib.parse.quote(segment, safe="")


class CyodaClient:
    PAGE_SIZE = 100  # entities per page when listing
    RENEW_BEFORE_S = 60  # renew a token this long before it expires

    def __init__(self, base_url: str, tenant: str, client_id: str, client_secret: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.tenant = tenant
        self.client_id = client_id
        self._basic = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
        self._token: str | None = None
        self._expires_at = 0.0  # time.monotonic() at which the token expires
        self._token_lock = threading.Lock()

    # ---- tokens -------------------------------------------------------
    def _renew(self) -> None:
        status, body = http("POST", f"{self.base_url}/tenants/{_quote(self.tenant)}/oauth/token",
                            b"grant_type=client_credentials",
                            {"Authorization": f"Basic {self._basic}",
                             "Content-Type": "application/x-www-form-urlencoded"})
        if status != 200:
            raise CyodaError(status, body.decode("utf-8", "replace"))
        answer = json.loads(body)
        self._token = answer["access_token"]
        self._expires_at = time.monotonic() + answer["expires_in"]

    def _bearer(self) -> str:
        with self._token_lock:
            if self._token is None or time.monotonic() >= self._expires_at - self.RENEW_BEFORE_S:
                self._renew()
            return self._token  # type: ignore[return-value]

    def _refused(self, token: str) -> None:
        """Drop a token the instance refused, unless another thread has
        already replaced it."""
        with self._token_lock:
            if self._token == token:
                self._token = None

    # ---- requests -----------------------------------------------------
    def _exchange(self, method: str, path: str, body: Any, params: dict[str, Any] | None,
                  accept: str) -> bytes:
        """One request with token renewal on 401; the answer's bytes. Raises
        CyodaError unless the status is 2xx."""
        url = self.base_url + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = None if body is None else json.dumps(body).encode("utf-8")
        for renewed in (False, True):
            token = self._bearer()
            headers = {"Authorization": f"Bearer {token}", "Accept": accept}
            if data is not None:
                headers["Content-Type"] = "application/json"
            status, answer = http(method, url, data, headers)
            if status != 401 or renewed:
                break
            self._refused(token)
        if not 200 <= status < 300:
            raise CyodaError(status, answer.decode("utf-8", "replace"))
        return answer

    def request(self, method: str, path: str, body: Any = None,
                params: dict[str, Any] | None = None) -> Any:
        """Send `body` as JSON to `path` under the API root and return the
        decoded answer. Raises CyodaError unless the status is 2xx."""
        answer = self._exchange(method, path, body, params, "application/json")
        return json.loads(answer) if answer.strip() else None

    # ---- entities -----------------------------------------------------
    def create(self, model: str, data: dict[str, Any]) -> str:
        """Create an entity of `model` and return its ID."""
        answer = self.request("POST", f"/entity/JSON/{_quote(model)}/{MODEL_VERSION}", data)
        return answer[0]["entityIds"][0]

    def get(self, entity_id: str) -> dict[str, Any]:
        """The entity: its `data` and its `meta`, which holds `state`."""
        return self.request("GET", f"/entity/{_quote(entity_id)}")

    def update(self, entity_id: str, data: dict[str, Any], transition: str | None = None) -> None:
        """Replace the entity's data; with `transition`, fire it in the same save."""
        path = f"/entity/JSON/{_quote(entity_id)}"
        if transition is not None:
            path += f"/{_quote(transition)}"
        self.request("PUT", path, data)

    def delete(self, entity_id: str) -> None:
        """Delete the entity. Cyoda keeps its history."""
        self.request("DELETE", f"/entity/{_quote(entity_id)}")

    def delete_where(self, model: str, condition: dict[str, Any]) -> int:
        """Delete every entity of `model` that matches `condition` (the search
        condition DSL), in one transaction: all of them or none. Returns how
        many were deleted."""
        answer = self.request("DELETE", f"/entity/{_quote(model)}/{MODEL_VERSION}", condition)
        return answer["deleteResult"]["numberOfEntititesRemoved"]

    def list(self, model: str) -> list[dict[str, Any]]:
        """Every entity of `model`. All pages are read at one consistency time,
        so they agree with each other."""
        at = self.request("GET", "/entity/consistency-time")["consistencyTime"]
        entities: list[dict[str, Any]] = []
        page = 0
        while True:
            batch = self.request("GET", f"/entity/{_quote(model)}/{MODEL_VERSION}",
                                 params={"pageSize": self.PAGE_SIZE, "pageNumber": page,
                                         "pointInTime": at})
            entities.extend(batch)
            if len(batch) < self.PAGE_SIZE:
                return entities
            page += 1

    def search(self, model: str, condition: dict[str, Any], limit: int = 10000) -> list[dict[str, Any]]:
        """The entities of `model` that match `condition` (a direct search),
        as their envelopes. A match set larger than `limit` is refused with
        the code SEARCH_RESULT_LIMIT."""
        answer = self._exchange("POST", f"/search/direct/{_quote(model)}/{MODEL_VERSION}",
                                condition, {"limit": limit}, "application/x-ndjson")
        return [json.loads(line) for line in answer.split(b"\n") if line.strip()]

    # ---- edge messages ------------------------------------------------
    def create_message(self, subject: str, payload: Any, metadata: dict[str, Any]) -> str:
        """Store `payload` as an edge message with flat `metadata`, and return
        its ID. A message is found only by its ID."""
        answer = self.request("POST", f"/message/new/{_quote(subject)}",
                              {"payload": payload, "metaData": metadata})
        return answer[0]["entityIds"][0]

    def get_message(self, message_id: str) -> dict[str, Any]:
        """The message: its `header`, `metaData` and `content`."""
        return self.request("GET", f"/message/{_quote(message_id)}")

    def delete_messages(self, message_ids: list[str]) -> None:
        """Delete the messages, in one call that is not a transaction: if it
        fails, some may be deleted. A message that is not there is not an
        error."""
        if not message_ids:
            return
        answer = self.request("DELETE", "/message", list(message_ids))
        if not all(batch.get("success") is True for batch in answer):
            raise CyodaError(200, json.dumps(answer))
