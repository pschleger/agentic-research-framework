"""A local cyoda-go instance on SQLite under JWT auth, owned by the ledger server.

Everything it keeps is in `<data_dir>/cyoda` (mode 0700): the RSA signing key,
the ledger server's M2M client secret, the database and the log. Setup follows
docs/spikes/cyoda-jwt-setup.md. Secrets never appear on a command line: the
admin token is signed by `cyoda token` from the key file named in its
environment, and tokens and client credentials travel in request headers.
"""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import socket
import subprocess
import tempfile
import time
from typing import IO

from .client import MODEL_VERSION, CyodaClient, CyodaError, http

DEFINITIONS = pathlib.Path(__file__).resolve().parent / "definitions"
MODELS = tuple(sorted(p.stem for p in (DEFINITIONS / "models").glob("*.json")))
WORKFLOWS = tuple(sorted(p.stem for p in (DEFINITIONS / "workflows").glob("*.json")))
CLIENT_ID = "ledger-server"
READY_TIMEOUT_S = 30.0
STOP_TIMEOUT_S = 10.0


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


def _in_use(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


class CyodaInstance:
    def __init__(self, data_dir: pathlib.Path | str, http_port: int = 47616,
                 grpc_port: int = 47617, admin_port: int = 47618, tenant: str = "arf") -> None:
        self.cyoda_dir = pathlib.Path(data_dir) / "cyoda"
        self.signing_key_path = self.cyoda_dir / "signing.pem"
        self.client_path = self.cyoda_dir / "client.json"
        self.db_path = self.cyoda_dir / "cyoda.db"
        self.log_path = self.cyoda_dir / "cyoda.log"
        self.http_port = http_port
        self.grpc_port = grpc_port
        self.admin_port = admin_port
        self.tenant = tenant
        self.base_url = f"http://127.0.0.1:{http_port}/api"
        found = shutil.which("cyoda")
        self.binary = os.path.abspath(found) if found else None
        self._process: subprocess.Popen[bytes] | None = None
        self._log: IO[bytes] | None = None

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

    def _require_binary(self) -> str:
        if self.binary is None:
            raise FileNotFoundError("cyoda is not on PATH")
        return self.binary

    def _prepare_dir(self) -> None:
        self.cyoda_dir.mkdir(parents=True, exist_ok=True)
        self.cyoda_dir.chmod(0o700)

    def running(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def start(self) -> None:
        """Start the instance and wait until it is ready. Does nothing if this
        object already runs it."""
        if self.running():
            return
        binary = self._require_binary()
        self._prepare_dir()
        busy = [p for p in (self.http_port, self.grpc_port, self.admin_port) if _in_use(p)]
        if busy:
            raise RuntimeError(f"port {busy[0]} on 127.0.0.1 is already in use")
        self._close_log()
        self._log = self.log_path.open("ab")
        self._process = subprocess.Popen([binary], env=self._environment(), cwd=self.cyoda_dir,
                                         stdin=subprocess.DEVNULL, stdout=self._log,
                                         stderr=subprocess.STDOUT)
        deadline = time.monotonic() + READY_TIMEOUT_S
        while time.monotonic() < deadline:
            if self._process.poll() is not None:
                self._close_log()
                raise RuntimeError(f"cyoda exited with status {self._process.returncode}; "
                                   f"see {self.log_path}")
            try:
                if http("GET", f"http://127.0.0.1:{self.admin_port}/readyz", timeout=1)[0] == 200:
                    return
            except CyodaError:
                pass
            time.sleep(0.05)
        self.stop()
        raise RuntimeError(f"cyoda was not ready within {READY_TIMEOUT_S:.0f} s; "
                           f"see {self.log_path}")

    def stop(self) -> None:
        """Stop the instance and wait for it to exit."""
        process, self._process = self._process, None
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=STOP_TIMEOUT_S)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        self._close_log()

    def _close_log(self) -> None:
        if self._log is not None:
            self._log.close()
            self._log = None

    # ---- provisioning -------------------------------------------------
    def provision(self) -> None:
        """Make the instance ready for the ledger server: signing key, running
        process, M2M client and its stored secret, locked models and imported
        workflows. Safe to run again."""
        self._prepare_dir()
        if not self.signing_key_path.exists():
            self._generate_signing_key()
        self.start()
        self._provision_client()
        client = self.client()
        for model in MODELS:
            sample = json.loads((DEFINITIONS / "models" / f"{model}.json").read_text())
            try:
                client.request("POST", f"/model/import/JSON/SAMPLE_DATA/{model}/{MODEL_VERSION}",
                               sample)
                client.request("PUT", f"/model/{model}/{MODEL_VERSION}/lock")
            except CyodaError as exc:
                if exc.code != "MODEL_ALREADY_LOCKED":
                    raise
        for model in WORKFLOWS:
            workflow = json.loads((DEFINITIONS / "workflows" / f"{model}.json").read_text())
            client.request("POST", f"/model/{model}/{MODEL_VERSION}/workflow/import",
                           {"importMode": "REPLACE", "workflows": [workflow]})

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
        result = subprocess.run([self._require_binary(), "token", "--tenant", self.tenant],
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
        """A client acting as the ledger server's M2M client."""
        stored = self._stored_client()
        if stored is None:
            raise FileNotFoundError(f"no client secret in {self.client_path}; provision first")
        return CyodaClient(self.base_url, self.tenant, stored["client_id"],
                           stored["client_secret"])
