# Spike: local Cyoda under JWT auth from a script

## Question

Can a script, with no manual step, start a local cyoda-go on SQLite with JWT auth, create the ledger server's M2M client, register a model, import a workflow, drive an entity through a named transition and read its audit history, on a developer's Mac and on a GitHub Actions runner?

## Method

One shell script, run unchanged on macOS (arm64) and in a GitHub Actions job on `ubuntu-latest` (amd64), both with cyoda 0.9.1. The script uses only `cyoda`, `curl`, `openssl` and `python3`. In Actions, cyoda is installed with the release's `install.sh`, pinned and with the signature check required.

## Result

Every step works on both platforms. The setup script and the CI job in the design can be built as designed.

### Environment

```
CYODA_STORAGE_BACKEND=sqlite
CYODA_SQLITE_PATH=<data dir>/cyoda.db
CYODA_IAM_MODE=jwt
CYODA_REQUIRE_JWT=true
CYODA_JWT_SIGNING_KEY_FILE=<data dir>/signing.pem
CYODA_HTTP_PORT=18080
CYODA_GRPC_PORT=19090
CYODA_ADMIN_PORT=19091
CYODA_SUPPRESS_BANNER=true
```

The signing key is an RSA-2048 PKCS#8 key: `openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out signing.pem`. Environment variables take precedence over the user config that `cyoda init` writes (`~/.config/cyoda/cyoda.env`), so an instance started this way is independent of any other cyoda configuration on the machine.

### Commands, in order

| Step | Command | Observed |
| --- | --- | --- |
| Start | `cyoda &`, then poll `GET http://127.0.0.1:19091/readyz` | Ready after 0.6 s on macOS and 0.25 s on the runner |
| Unauthenticated call | `GET /api/entity/Attempt/1` and `POST /api/entity/JSON/Attempt/1` with no token | `401` for both |
| Admin token | `cyoda token --tenant arf` with the same `CYODA_JWT_*` environment | A token carrying `ROLE_ADMIN` only; it lives 300 s |
| M2M client | `POST /api/clients?clientId=ledger-server` with the admin token | `client_id`, a 64-hex `client_secret` shown once, roles `["ROLE_M2M"]` |
| Admin token on data | `GET /api/model/` with the admin token | `403`: data operations need `ROLE_M2M` |
| Client token | `POST /api/tenants/arf/oauth/token`, HTTP Basic `ledger-server:<secret>`, body `grant_type=client_credentials` | `access_token`, valid 300 s |
| Model | `POST /api/model/import/JSON/SAMPLE_DATA/Attempt/1` with a sample entity as the body, then `PUT /api/model/Attempt/1/lock` | Model ID, then `200` |
| Workflow | `POST /api/model/Attempt/1/workflow/import` with `importMode: "REPLACE"` and one workflow (`version: "1.5"`, states `open` and `candidate`, one manual transition `submit`) | `{"success":true}` |
| Create | `POST /api/entity/JSON/Attempt/1` | `[{"entityIds":[<uuid>],"transactionId":<uuid>}]`; `meta.state` is `open` |
| Transition | `PUT /api/entity/JSON/<id>/submit` with the entity body | `meta.state` is `candidate`; `GET /api/entity/<id>/transitions` returns `[]` |
| Disallowed transition | `PUT /api/entity/JSON/<id>/submit` again | `400` |
| Audit | `GET /api/audit/entity/<id>` | `{"items": [...], "pagination": ...}`, newest first: `EntityChange` and `StateMachine` events, including `Transition "submit": open → candidate`, each with actor `{"id": "ledger-server", "kind": "service", "legalId": "arf"}` |

Tokens are passed to `curl` on standard input (`-H @-`, and `-K-` for the Basic credentials), so they never appear on a command line.

### GitHub Actions

```yaml
- uses: sigstore/cosign-installer@v3
- run: |
    curl -fsSL https://github.com/cyoda/cyoda-go/releases/download/v0.9.1/install.sh \
      | CYODA_VERSION=v0.9.1 CYODA_COSIGN_VERIFY=required sh
    echo "$HOME/.local/bin" >> "$GITHUB_PATH"
```

`CYODA_COSIGN_VERIFY=required` needs `cosign` on `PATH`, which the `cosign-installer` action provides. The install verifies the checksum and the keyless signatures, installs to `~/.local/bin` (not on the runner's `PATH` by default, hence the last line) and runs `cyoda init`. Install takes about 5 s and the whole script about 1 s.

### macOS and the runner

No difference in behaviour. The script's only platform-sensitive parts are the tools it shells out to, and `openssl`, `curl` and `python3` are present on both.

## Consequences for the design

- The architecture in section 3 stands: agents cannot use the local API without a token, and the only credential is the M2M client secret, which the ledger server holds.
- **The audit actor is always the M2M client.** Cyoda records `ledger-server` as the actor of every change. The agent that asked for the change must be carried in the entity data or the transition's evidence by the ledger server, as the file ledger's events do.
- **The admin token cannot reach data, and the M2M client cannot create clients.** Setup needs both: the admin token (signed offline from the signing key) to create the client, then the client's own token to import models and workflows.
- **Tokens live 300 s by default.** The ledger server refreshes its `client_credentials` token as it runs; setup finishes well inside one token's life.
- **The client secret is shown once.** Setup stores it in the plugin's data directory at creation. A re-run that finds the client already present (`409 M2M_CLIENT_EXISTS`) and no stored secret resets the secret.
- **A transition is fired by a save.** `PUT /api/entity/JSON/<id>/<transition>` takes the entity body, so the ledger server writes the new entity content and fires the transition in one call, after its own guards pass. Cyoda refuses a transition the workflow does not allow from the current state, which backs up the transition graph in the guards.
- **Models are locked before use**, and the workflow import replaces the model's workflows, so setup is re-runnable.
