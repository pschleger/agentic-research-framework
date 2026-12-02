"""A local cyoda-go instance on SQLite under JWT auth, run by the ledger service.

Everything it keeps is in `<data_dir>/cyoda` (mode 0700): the RSA signing key,
the ledger service's M2M client secret, the database, the log, the record
of the running process (pid, start time and executable), and the lock a start
is made under. The record lets a
later start recognise an instance whose starter exited, and use it rather than
refuse its ports. Setup follows
docs/spikes/cyoda-jwt-setup.md. Secrets never appear on a command line: the
admin token is signed by `cyoda token` from the key file named in its
environment, and tokens and client credentials travel in request headers.
"""
from __future__ import annotations

import fcntl
import json
import os
import pathlib
import signal
import socket
import subprocess
import tempfile
import time
from typing import IO, Any, Callable

from .client import MODEL_VERSION, CyodaClient, CyodaError, http
from .process import boot_id, process_info

DEFINITIONS = pathlib.Path(__file__).resolve().parent / "definitions"
MODELS = tuple(sorted(p.stem for p in (DEFINITIONS / "models").glob("*.json")))
WORKFLOWS = tuple(sorted(p.stem for p in (DEFINITIONS / "workflows").glob("*.json")))
# Unique keys declared on a model before it is locked. No two Event entities
# hold the same seq, so the stored event log can never hold an event twice.
UNIQUE_KEYS = {"Event": [{"id": "seq", "fields": ["$.seq"]}]}
CLIENT_ID = "ledger-server"
READY_TIMEOUT_S = 30.0
STOP_TIMEOUT_S = 10.0
START_LOCK_TIMEOUT_S = 90.0  # longer than one starter's readiness wait, twice, and its stop


def _write_private(path: pathlib.Path, data: bytes) -> None:
    """Write `path` with mode 0600, replacing it in one step."""
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporary, path)
    except BaseException:
        os.unlink(temporary)
        raise


def _well_formed(record: Any) -> bool:
    """Whether a read record has the shape `_record` writes."""
    if not isinstance(record, dict):
        return False
    pid, started, ports = record.get("pid"), record.get("started"), record.get("ports")
    return (type(pid) is int and pid > 0
            and type(started) in (int, float)
            and isinstance(record.get("path"), str) and isinstance(record.get("boot"), str)
            and isinstance(ports, list) and len(ports) == 3
            and all(type(p) is int for p in ports))


def _in_use(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


class CyodaInstance:
    def __init__(self, data_dir: pathlib.Path | str, binary: str, http_port: int,
                 grpc_port: int, admin_port: int, tenant: str = "arf",
                 detached: bool = False) -> None:
        """`binary` is the `cyoda` executable to run. A `detached` instance is
        launched in a session of its own, so that a signal sent to the
        caller's process group (Ctrl-C in its terminal) does not reach it."""
        self.cyoda_dir = pathlib.Path(data_dir) / "cyoda"
        self.signing_key_path = self.cyoda_dir / "signing.pem"
        self.client_path = self.cyoda_dir / "client.json"
        self.db_path = self.cyoda_dir / "cyoda.db"
        self.log_path = self.cyoda_dir / "cyoda.log"
        self.pid_path = self.cyoda_dir / "cyoda.pid"
        self.start_lock_path = self.cyoda_dir / "start.lock"
        self.http_port = http_port
        self.grpc_port = grpc_port
        self.admin_port = admin_port
        self.tenant = tenant
        self.base_url = f"http://127.0.0.1:{http_port}/api"
        self.binary = os.path.abspath(binary)
        self.detached = detached
        self._process: subprocess.Popen[bytes] | None = None
        self._log: IO[bytes] | None = None
        self._adopted: dict[str, Any] | None = None  # a recorded process this object uses

    # ---- process ------------------------------------------------------
    def _environment(self) -> dict[str, str]:
        """The instance's whole environment. User and working-directory cyoda
        configuration is kept out: XDG_CONFIG_HOME and the working directory
        are the instance's own directory."""
        env = {
            "HOME": os.environ.get("HOME", str(self.cyoda_dir)),
            "XDG_CONFIG_HOME": str(self.cyoda_dir),
            "CYODA_STORAGE_BACKEND": "sqlite",
            "CYODA_SQLITE_PATH": str(self.db_path),
            "CYODA_IAM_MODE": "jwt",
            "CYODA_REQUIRE_JWT": "true",
            "CYODA_JWT_SIGNING_KEY_FILE": str(self.signing_key_path),
            "CYODA_HTTP_PORT": str(self.http_port),
            "CYODA_GRPC_PORT": str(self.grpc_port),
            "CYODA_ADMIN_PORT": str(self.admin_port),
            "CYODA_HTTP_BIND_ADDRESS": "127.0.0.1",
            "CYODA_GRPC_BIND_ADDRESS": "127.0.0.1",
            "CYODA_ADMIN_BIND_ADDRESS": "127.0.0.1",
            "CYODA_SUPPRESS_BANNER": "true",
        }
        if "TMPDIR" in os.environ:
            env["TMPDIR"] = os.environ["TMPDIR"]
        return env

    def _prepare_dir(self) -> None:
        self.cyoda_dir.mkdir(parents=True, exist_ok=True)
        self.cyoda_dir.chmod(0o700)

    def running(self) -> bool:
        if self._process is not None:
            return self._process.poll() is None
        return self._adopted is not None and self._is_alive(self._adopted)

    # The record of the running process.
    def _ports(self) -> list[int]:
        return [self.http_port, self.grpc_port, self.admin_port]

    def _record(self, pid: int) -> None:
        info = process_info(pid)
        if info is not None:
            _write_private(self.pid_path, json.dumps(
                {"pid": pid, "started": info.started, "path": info.path,
                 "boot": boot_id(), "ports": self._ports()}).encode() + b"\n")

    def _recorded(self) -> dict[str, Any] | None:
        """The record, if it is well formed and still names the process it
        recorded. Only such a process is ever signalled or used."""
        try:
            record = json.loads(self.pid_path.read_text())
        except (OSError, ValueError):
            return None
        if not _well_formed(record):
            return None
        return record if self._is_alive(record) else None

    @staticmethod
    def _is_alive(record: dict[str, Any]) -> bool:
        """Whether the recorded process still runs: same pid, start time,
        executable and boot."""
        try:
            info = process_info(record["pid"])
            same_boot = record["boot"] == boot_id()
        except OSError:
            return False
        return (same_boot and info is not None and info.started == record["started"]
                and info.path == record["path"])

    def ports_held_elsewhere(self) -> bool:
        """Whether one of the instance's ports is in use by anything other
        than its own recorded process on those ports."""
        recorded = self._recorded()
        if recorded is not None and recorded["ports"] == self._ports():
            return False
        return any(_in_use(port) for port in self._ports())

    def _wait_ready(self, alive: Callable[[], bool]) -> bool:
        """Wait until the instance answers /readyz. False if its process exits
        (`alive` turns false) or if it is not ready in time."""
        deadline = time.monotonic() + READY_TIMEOUT_S
        while time.monotonic() < deadline:
            if not alive():
                return False
            try:
                ready = http("GET", f"http://127.0.0.1:{self.admin_port}/readyz",
                             timeout=1)[0] == 200
            except CyodaError:
                ready = False
            if ready:
                return True
            time.sleep(0.05)
        return False

    def start(self, replace: bool = True) -> None:
        """Start the instance and wait until it is ready. Its output goes to
        `log_path`, which the caller names to the person. Does nothing if this
        object already runs it. A recorded process that is still this
        instance's, on this instance's ports, is used as it is; one on other
        ports, or that does not become ready, is stopped and a new one started.
        Ports held by anything else are refused.

        With `replace` false, a recorded process is never signalled and, while
        it lives, nothing is launched beside it on the same data directory:
        one that cannot be used is left running and RuntimeError says why.

        Everything from reading the record to writing it is done under a lock
        on `start_lock_path`, so two starters of one data directory (a session
        and the case UI) never both find no record and both launch."""
        if self.running():
            return
        self._prepare_dir()
        fd = os.open(self.start_lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            deadline = time.monotonic() + START_LOCK_TIMEOUT_S
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise RuntimeError(
                            f"another process has been starting cyoda for this project for "
                            f"{START_LOCK_TIMEOUT_S:.0f} s (it holds {self.start_lock_path}). "
                            "End it, then try again") from None
                    time.sleep(0.05)
            self._start(replace)
        finally:
            os.close(fd)

    def _start(self, replace: bool) -> None:
        recorded = self._recorded()
        if recorded is not None:
            on_ports = recorded["ports"] == self._ports()
            if on_ports and self._wait_ready(lambda: self._is_alive(recorded)):
                self._adopted = recorded
                return
            if replace:
                self._stop_recorded(recorded)
                self.pid_path.unlink(missing_ok=True)
            elif self._is_alive(recorded):
                found = (f"did not become ready on ports {self._ports()} within "
                         f"{READY_TIMEOUT_S:.0f} s" if on_ports else
                         f"runs on ports {recorded['ports']}, not on {self._ports()}")
                raise RuntimeError(f"the cyoda process recorded in {self.pid_path} (pid "
                                   f"{recorded['pid']}) {found}. It was left running")
        busy = [p for p in self._ports() if _in_use(p)]
        if busy:
            raise RuntimeError(f"port {busy[0]} on 127.0.0.1 is already in use")
        self._close_log()
        self._log = self.log_path.open("ab")
        self._process = subprocess.Popen([self.binary], env=self._environment(),
                                         cwd=self.cyoda_dir, stdin=subprocess.DEVNULL,
                                         stdout=self._log, stderr=subprocess.STDOUT,
                                         start_new_session=self.detached)
        try:
            self._record(self._process.pid)
            if not self._wait_ready(self.running):
                if self._process.poll() is not None:
                    raise RuntimeError(f"cyoda exited with status {self._process.returncode}")
                raise RuntimeError(f"cyoda did not become ready on ports {self._ports()} "
                                   f"within {READY_TIMEOUT_S:.0f} s")
        except BaseException:
            self.stop()
            raise

    def stop(self) -> None:
        """Stop the instance and wait for it to exit."""
        process, self._process = self._process, None
        adopted, self._adopted = self._adopted, None
        try:
            if process is not None:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=STOP_TIMEOUT_S)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
            elif adopted is not None:
                self._stop_recorded(adopted)
        finally:
            # Another starter may have recorded its own process meanwhile.
            pid = process.pid if process is not None else adopted and adopted["pid"]
            if pid is not None:
                recorded = self._recorded()
                if recorded is None or recorded["pid"] == pid:
                    self.pid_path.unlink(missing_ok=True)
            self._close_log()

    @property
    def launched(self) -> bool:
        """Whether this object started the process it runs."""
        return self._process is not None

    def release(self) -> None:
        """Forget the process, launched or adopted, without signalling it. Its
        pid record stays, so a later start adopts it. `running()` is false
        afterwards."""
        self._process = None
        self._adopted = None
        self._close_log()

    def _stop_recorded(self, record: dict[str, Any]) -> None:
        """Stop a recorded process whose identity is verified, which need not
        be this object's child."""
        pid = record["pid"]
        for sig in (signal.SIGTERM, signal.SIGKILL):
            if not self._is_alive(record):
                return
            try:
                os.kill(pid, sig)
            except (ProcessLookupError, PermissionError):
                return  # it exited, and the pid is no longer its
            deadline = time.monotonic() + STOP_TIMEOUT_S
            while time.monotonic() < deadline and self._is_alive(record):
                try:
                    os.waitpid(pid, os.WNOHANG)  # reaps it if it is a child after all
                except ChildProcessError:
                    pass
                time.sleep(0.05)

    def _close_log(self) -> None:
        if self._log is not None:
            self._log.close()
            self._log = None

    # ---- provisioning -------------------------------------------------
    def provision(self) -> None:
        """Make the instance ready for the ledger service: signing key, running
        process, M2M client and its stored secret, locked models and imported
        workflows. Safe to run again. If it fails, a process it launched is
        stopped."""
        self._prepare_dir()
        if not self.signing_key_path.exists():
            self._generate_signing_key()
        launched = self._process
        self.start()
        try:
            self._provision_client()
            self._import_definitions()
        except BaseException:
            if self._process is not launched:  # this call launched the process
                self.stop()
            raise

    def _import_definitions(self) -> None:
        """Import every model, declare its unique keys and lock it, and import
        the workflows."""
        client = self.client()
        for model in MODELS:
            sample = json.loads((DEFINITIONS / "models" / f"{model}.json").read_text())
            try:
                client.request("POST", f"/model/import/JSON/SAMPLE_DATA/{model}/{MODEL_VERSION}",
                               sample)
                if model in UNIQUE_KEYS:
                    client.request("PUT", f"/model/{model}/{MODEL_VERSION}/unique-keys",
                                   {"uniqueKeys": UNIQUE_KEYS[model]})
                client.request("PUT", f"/model/{model}/{MODEL_VERSION}/lock")
            except CyodaError as exc:
                if exc.code != "MODEL_ALREADY_LOCKED":
                    raise
                self._check_unique_keys(client, model)
        for model in WORKFLOWS:
            workflow = json.loads((DEFINITIONS / "workflows" / f"{model}.json").read_text())
            client.request("POST", f"/model/{model}/{MODEL_VERSION}/workflow/import",
                           {"importMode": "REPLACE", "workflows": [workflow]})

    def _check_unique_keys(self, client: CyodaClient, model: str) -> None:
        """Refuse a locked model whose unique keys are not the ones declared.
        A locked model takes no keys, and unlocking it needs it to be empty,
        so such an instance cannot be repaired in place."""
        stored = client.request("GET", f"/model/export/SIMPLE_VIEW/{model}/{MODEL_VERSION}")
        held = stored.get("uniqueKeys") or []
        declared = UNIQUE_KEYS.get(model, [])
        if held != declared:
            raise RuntimeError(
                f"the {model} model of the cyoda instance in {self.cyoda_dir} has unique keys "
                f"{held}, not {declared}. Its data predates them and cannot be changed in "
                f"place: stop the instance and replace {self.cyoda_dir} before provisioning")

    def _generate_signing_key(self) -> None:
        fd, temporary = tempfile.mkstemp(dir=self.cyoda_dir, prefix=".signing.")
        os.close(fd)
        try:
            subprocess.run(["openssl", "genpkey", "-algorithm", "RSA",
                            "-pkeyopt", "rsa_keygen_bits:2048", "-out", temporary],
                           check=True, capture_output=True)
            os.chmod(temporary, 0o600)
            os.replace(temporary, self.signing_key_path)
        except BaseException:
            os.unlink(temporary)
            raise

    def _admin_headers(self) -> dict[str, str]:
        result = subprocess.run([self.binary, "token", "--tenant", self.tenant],
                                env=self._environment(), cwd=self.cyoda_dir,
                                capture_output=True, text=True)
        if result.returncode != 0:
            raise RuntimeError(f"cyoda token failed: {result.stderr.strip()}")
        return {"Authorization": f"Bearer {result.stdout.strip()}"}

    def _stored_client(self) -> dict[str, str] | None:
        try:
            return json.loads(self.client_path.read_text())
        except FileNotFoundError:
            return None

    def _works(self, stored: dict[str, str]) -> bool:
        try:
            CyodaClient(self.base_url, self.tenant, stored["client_id"],
                        stored["client_secret"])._renew()
        except CyodaError as exc:
            if exc.status == 401:
                return False
            raise
        return True

    def _provision_client(self) -> None:
        """Create the M2M client and store its secret. If the client exists and
        no working secret is stored, reset the secret."""
        headers = self._admin_headers()
        status, body = http("POST", f"{self.base_url}/clients?clientId={CLIENT_ID}",
                            headers=headers)
        exists = CyodaError(status, body.decode("utf-8", "replace")).code == "M2M_CLIENT_EXISTS"
        if status == 409 and exists:
            stored = self._stored_client()
            if stored is not None and stored.get("client_id") == CLIENT_ID and self._works(stored):
                return
            status, body = http("PUT", f"{self.base_url}/clients/{CLIENT_ID}/secret",
                                headers=headers)
        if status != 200:
            raise CyodaError(status, body.decode("utf-8", "replace"))
        answer = json.loads(body)
        _write_private(self.client_path, json.dumps(
            {"client_id": answer["client_id"], "client_secret": answer["client_secret"]},
            indent=2).encode() + b"\n")

    def client(self) -> CyodaClient:
        """A client acting as the ledger service's M2M client."""
        stored = self._stored_client()
        if stored is None:
            raise FileNotFoundError(f"no client secret in {self.client_path}; provision first")
        return CyodaClient(self.base_url, self.tenant, stored["client_id"],
                           stored["client_secret"])
