"""A small HTTP client for a cyoda-go instance, acting as one M2M client.

It obtains a `client_credentials` token, renews it shortly before it expires
and once more when a call answers 401. The client secret travels only in the
Basic header of the token request and the token only in the Bearer header.
Requests never go through a proxy. One client may be used from several
threads.

A port on localhost says nothing about who listens on it. A client made by
the instance that runs cyoda-go is given that instance's `serving` check: it
sends nothing unless the instance's process is alive, and sends the client
secret for a token only once the instance has confirmed that this process
holds the listening sockets.
"""
from __future__ import annotations

import base64
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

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


class CyodaUnavailable(CyodaError):
    """Nothing was sent: the instance's own process is not the one that would
    receive it. `reason` says why."""

    def __init__(self, reason: str) -> None:
        super().__init__(0, reason)
        self.reason = reason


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
    AUDIT_PAGE_SIZE = 1000
    RENEW_BEFORE_S = 60  # renew a token this long before it expires

    def __init__(self, base_url: str, tenant: str, client_id: str, client_secret: str,
                 serving: Callable[[bool], None] | None = None) -> None:
        """`serving(ports)` raises CyodaUnavailable unless the instance's
        process is alive and, with `ports`, holds its listening sockets."""
        self._serving = serving
        self.base_url = base_url.rstrip("/")
        self.tenant = tenant
        self.client_id = client_id
        self._basic = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
        self._token: str | None = None
        self._expires_at = 0.0  # time.monotonic() at which the token expires
        self._token_lock = threading.Lock()

    # ---- tokens -------------------------------------------------------
    def _check_serving(self, ports: bool = False) -> None:
        if self._serving is not None:
            self._serving(ports)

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
                self._check_serving(ports=True)  # before the client secret is sent
                self._renew()
            return self._token  # type: ignore[return-value]

    def _refused(self, token: str) -> None:
        """Drop a token the instance refused, unless another thread has
        already replaced it."""
        with self._token_lock:
            if self._token == token:
                self._token = None

    # ---- requests -----------------------------------------------------
    def request(self, method: str, path: str, body: Any = None,
                params: dict[str, Any] | None = None) -> Any:
        """Send `body` as JSON to `path` under the API root and return the
        decoded answer. Raises CyodaError unless the status is 2xx, and
        CyodaUnavailable, with nothing sent, when the instance's process is
        not the one listening."""
        url = self.base_url + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = None if body is None else json.dumps(body).encode("utf-8")
        for renewed in (False, True):
            token = self._bearer()
            self._check_serving()  # before the token is sent
            headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
            if data is not None:
                headers["Content-Type"] = "application/json"
            status, answer = http(method, url, data, headers)
            if status != 401 or renewed:
                break
            self._refused(token)
        if not 200 <= status < 300:
            raise CyodaError(status, answer.decode("utf-8", "replace"))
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

    def audit(self, entity_id: str) -> list[dict[str, Any]]:
        """Every audit event of the entity, newest first."""
        events: list[dict[str, Any]] = []
        params: dict[str, Any] = {"limit": self.AUDIT_PAGE_SIZE}
        while True:
            answer = self.request("GET", f"/audit/entity/{_quote(entity_id)}", params=params)
            events.extend(answer["items"])
            pagination = answer.get("pagination") or {}
            if not pagination.get("hasNext"):
                return events
            params["cursor"] = pagination["nextCursor"]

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

    def delete_message(self, message_id: str) -> None:
        self.request("DELETE", f"/message/{_quote(message_id)}")
