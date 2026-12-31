# llm-router

[![CI](https://github.com/shu0819-sjy/llm-router/actions/workflows/ci.yml/badge.svg)](https://github.com/shu0819-sjy/llm-router/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](./LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/)
[![Version](https://img.shields.io/badge/version-0.3.3-blue.svg)](./pyproject.toml)

llm-router is a single-node LLM gateway built with FastAPI. Point your client at one Chat Completions endpoint to route requests to OpenAI, Anthropic, DeepSeek, or Qwen. The gateway handles failover and records token usage and cost in SQLite. See [Compatibility scope](#compatibility-scope) before switching an existing OpenAI client.

## Features

- OpenAI-compatible Chat Completions (JSON and SSE) and Models list — the full extent of OpenAI API compatibility (see below)
- Multi-provider adapters: OpenAI, Anthropic (Claude), DeepSeek, Qwen
- Routing by API key and model prefix
- Failover with timeout budget and circuit breaker
- Tool-call fallback: capability-filtered routing for `tools` / `tool_choice` requests, with structured errors when no tool-capable provider remains
- Per-key token-bucket rate limiting
- SQLite usage and cost tracking with versioned prices and prompt cache accounting
- Minimal admin panel at `/panel/`
- Split health endpoints plus legacy `/health`, optional Prometheus `/metrics`
- Docker Compose one-command run
- GitHub Actions CI (see [`.github/workflows/ci.yml`](./.github/workflows/ci.yml))

## Compatibility scope

llm-router is **OpenAI-compatible for exactly the following API surface, and nothing more**:

| Supported | Notes |
|-----------|-------|
| `POST /v1/chat/completions` (JSON) | Request/response follows the OpenAI Chat Completions shape |
| `POST /v1/chat/completions` (SSE) | `stream: true` returns `text/event-stream` chunks |
| `GET /v1/models` | OpenAI-shaped model list (from the price catalog) |

**Explicitly not supported** (requests to these paths are not implemented — do not expect OpenAI SDK methods for them to work):

- `POST /v1/completions` (legacy completions)
- `/v1/embeddings`, `/v1/images`, `/v1/audio/*`, `/v1/files`, `/v1/batches`, `/v1/fine_tuning/*`
- OpenAI organization/project header semantics, batch/webhook delivery

**Provider capability caveats:**

- `tools`, `tool_choice`, and `response_format` are forwarded as-is to OpenAI-compatible upstreams (OpenAI, DeepSeek, Qwen); whether they take effect depends on that upstream.
- Tool-call fallback: requests that carry `tools` or `tool_choice` are routed only to providers that support tool calling; when the preferred candidate cannot serve them, failover continues to the next tool-capable provider within the same timeout budget, and if none remains the gateway returns a structured error that names the unsupported field instead of silently dropping it.
- Anthropic-routed requests carrying `tools` / `tool_choice` / `response_format` are not mapped by the Anthropic adapter; such requests fail over to a tool-capable provider under the rule above rather than reaching Anthropic.
- Undocumented request fields are passed through where possible, but byte-identical upstream passthrough is not guaranteed.

## Quick start

Run the gateway with Docker Compose or Python 3.11+. From the repository root, copy `.env.example` to `.env` with `cp .env.example .env` (`Copy-Item .env.example .env` in PowerShell). The example enables development mode and sets `sk-demo-key` for local testing.

### Start the gateway

With Docker Compose:

```bash
docker compose up --build -d
```

Without Docker, create a virtual environment:

```bash
python -m venv .venv
```

Activate it with `source .venv/bin/activate` in Bash or `.venv\Scripts\Activate.ps1` in PowerShell. Install dependencies and start the gateway:

```bash
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Check readiness and list the model IDs in the local price catalog. Neither request needs upstream credentials. In PowerShell, use `curl.exe` in place of `curl`.

```bash
curl -fsS http://localhost:8000/health/ready
curl -fsS http://localhost:8000/v1/models \
  -H 'Authorization: Bearer sk-demo-key'
```

### Send a chat request

Set `DEEPSEEK_API_KEY` in `.env` and restart the gateway. The gateway key in the request authenticates to llm-router; the provider key stays in `.env`.

```bash
curl -fsS http://localhost:8000/v1/chat/completions \
  -H 'Authorization: Bearer sk-demo-key' \
  -H 'Content-Type: application/json' \
  -d '{"model":"deepseek-chat","messages":[{"role":"user","content":"hi"}]}'
```

The panel is at `/panel/`. Before running outside local development, set `LLM_ROUTER_ENV=production`, replace the demo keys, and set a strong, unique `LLM_ROUTER_ADMIN_TOKEN`. Production rejects empty or known placeholder admin tokens.

## Architecture

Chat requests share authentication, per-key rate limiting, and model/capability routing. The orchestrator skips open circuits and retries eligible failures on the next candidate within its time budget.

```mermaid
flowchart LR
  Client[Client] --> Auth[API key authentication]
  Auth --> Limit[Per-key rate limiter] --> Route[Model and capability routing]
  Route --> Failover[Failover and circuit breakers]
  Failover --> Providers[Provider adapters]
  Providers --> Result[JSON response or SSE stream]
  Result --> Ledger[(SQLite usage ledger)]
  Panel[Admin panel] --> Ledger
```

For streaming responses, failover stops at the first valid Server-Sent Events (SSE) `data:` chunk. The gateway keeps the same provider afterward and closes the upstream stream when the client disconnects. See [module boundaries](./docs/ARCHITECTURE.md) for the request path and package responsibilities.

### Cache accounting

The ledger counts cached tokens inside `prompt_tokens`, not in addition to them. It uses the first valid cache count from `usage.cached_tokens`, `usage.prompt_tokens_details.cached_tokens`, or DeepSeek’s `usage.prompt_cache_hit_tokens`, capped at the prompt total. For Anthropic JSON responses, cache reads and writes both count toward the prompt total. Reads use the cache rate, and writes use the ordinary input rate.

For OpenAI-compatible streams, set `stream_options.include_usage` to `true` if the upstream supports it. A stream without a usage report produces an `unavailable` event with no inferred cost. The Anthropic streaming adapter does not report usage.

Pass `cached_input_per_1m_usd` to the Python price store’s `set_price` method to set the cache rate. Omit it to use the ordinary input rate, or pass `0.0` to make cached input free. The ledger saves the price quote and the calculated input cost with each event. Seeded prices are illustrative, not live provider prices.

The admin endpoints `/panel/api/usage` and `/panel/api/usage/recent` report `cached_tokens`, `cache_hit_rate` (cached tokens divided by prompt tokens), and `effective_input_price_per_1m_usd` (input cost divided by priced prompt tokens, multiplied by one million). Summaries weight rates by token count, not request count. Both rates are `0.0` without input; the effective price is `null` when input exists but no price is available.

## Configuration

See [`.env.example`](./.env.example). Common settings:

| Variable | Default | Meaning |
|----------|---------|---------|
| `LLM_ROUTER_ENV` | `production` | Runtime mode: `production` (default), `development`, or `test`. Outside development/test, insecure admin tokens are rejected. |
| `LLM_ROUTER_PORT` | `8000` | Listen port |
| `LLM_ROUTER_DB_PATH` | `./data/llm_router.db` | SQLite path |
| `LLM_ROUTER_DEPLOYMENT_MODE` | `single-node` | Deployment contract; only `single-node` is supported until a shared state backend is added. |
| `LLM_ROUTER_REPLICA_COUNT` | `1` | Declared process count; values other than `1` fail startup instead of silently running with inconsistent state. |
| `LLM_ROUTER_ADMIN_TOKEN` | — | **Required** for panel APIs. Outside development: ≥ `ADMIN_TOKEN_MIN_LENGTH`, mixed character classes, not a placeholder. |
| `LLM_ROUTER_ADMIN_TOKEN_MIN_LENGTH` | `24` | Production admin-token length floor. |
| `LLM_ROUTER_RATE_LIMIT_SECRET` | — | Optional HMAC secret for rate-limit bucket digests. If unset, a process-local secret is derived; set explicitly in multi-instance deployments. |
| `LLM_ROUTER_MAX_BODY_BYTES` | `2097152` | Max request body size (413 `request_too_large`). |
| `LLM_ROUTER_MAX_MESSAGES` / `MAX_TOOLS` | `512` / `64` | Chat schema bounds (400). |
| `LLM_ROUTER_MAX_CONCURRENT_CHAT_REQUESTS` | `64` | In-flight `/v1/chat/*` cap (429). |
| `LLM_ROUTER_DIAGNOSTICS_AUTH` | `auto` | Auth for `/health/providers` + `/metrics`: `auto` (admin outside development), `admin`, or `public`. |
| `LLM_ROUTER_ALLOW_PRIVATE_PROVIDER_URLS` | `false` | Dev-only SSRF override for loopback/private provider base URLs. |
| `LLM_ROUTER_DEFAULT_TIMEOUT_MS` | `30000` | Per-attempt upstream timeout (ms); sized for real LLM calls |
| `LLM_ROUTER_FAILOVER_BUDGET_MS` | `60000` | Total failover budget (ms) across candidates |
| `LLM_ROUTER_CB_FAILURE_THRESHOLD` | `3` | Failures before opening a circuit |
| `LLM_ROUTER_CB_RECOVERY_TIMEOUT_S` | `30` | Open → half-open wait |
| `LLM_ROUTER_RATE_CAPACITY` | `60` | Token-bucket capacity |
| `LLM_ROUTER_RATE_REFILL_PER_S` | `1.0` | Refill rate |
| `LLM_ROUTER_ENABLE_PROMETHEUS` | `false` | Expose `/metrics` (still subject to diagnostics auth) |
| `LLM_ROUTER_PROVIDER_ORDER` | `deepseek,openai,anthropic,qwen` | Failover order among prefix-compatible providers |
| `LLM_ROUTER_API_KEYS` | `name:key[:provider]` | Bootstrap gateway keys |
| `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` / `DEEPSEEK_API_KEY` / `QWEN_API_KEY` | | Upstream credentials |

Do not commit `.env`.

## API

| Method | Path | Auth | Notes |
|--------|------|------|-------|
| `POST` | `/v1/chat/completions` | API key | JSON or SSE (`stream=true`) |
| `GET` | `/v1/models` | API key | OpenAI-compatible model list |
| `GET` | `/health` | none | Legacy aggregate status (`status`, `version`, `uptime_s`, `providers`, `db`) |
| `GET` | `/health/live` | none | Process liveness (no dependency checks) |
| `GET` | `/health/ready` | none | Readiness (fails when DB is not ready) |
| `GET` | `/health/providers` | diagnostics auth | Per-provider detail; gated by `LLM_ROUTER_DIAGNOSTICS_AUTH` |
| `GET` | `/metrics` | diagnostics auth | Prometheus (optional); same auth policy as `/health/providers` |
| `GET` | `/panel/` | — | Admin UI |
| `*` | `/panel/api/*` | Admin token | Keys, providers, usage |

## Tests

The commands match the configured Ruff, mypy, and pytest CI gates. They use fake providers or local HTTP transports and do not contact live upstream APIs:

```bash
python -m pytest -q --cov=app --cov-report=term-missing
ruff check app tests scripts
ruff format --check app tests scripts
mypy app
```

CI enforces an 80% coverage floor for `app/`. Run `python scripts/bench_failover.py` separately for a synthetic failover benchmark with fake upstreams.

### Local verification

Observed on Windows with Python 3.13.1 (live provider opt-in disabled):

| Command | Result |
|---------|--------|
| `python -m pytest -q --cov=app --cov-report=term-missing` | 254 passed, 0 failed, 18 deselected; 90.77% total coverage; one SQLite `ResourceWarning` |
| `python -m pytest -m integration -q` | 18 skipped, 0 failed, 254 deselected |
| `ruff check app tests scripts` | Passed with Ruff 0.16.7 |
| `ruff format --check app tests scripts` | 72 files already formatted |
| `mypy app` | Passed with no issues in 42 source files |

The local Docker daemon was unavailable, so the container smoke and GitHub Actions jobs were not run as part of this verification.

### Opt-in live provider integration matrix

Integration tests under `tests/integration/` are **never selected by default**. They are double-gated: the `integration` marker is deselected by default pytest options, and every live case additionally skips unless `LLM_ROUTER_RUN_INTEGRATION=1` **and** the specific provider credential is present. CI runs with the flag unset and verifies the lane stays fully skipped.

```bash
export LLM_ROUTER_RUN_INTEGRATION=1   # Windows PowerShell: $env:LLM_ROUTER_RUN_INTEGRATION=1
export OPENAI_API_KEY=                # set your key; and/or ANTHROPIC_API_KEY / DEEPSEEK_API_KEY / QWEN_API_KEY
python -m pytest -m integration -q
```

The live matrix covers each configured provider × {sync, SSE} × {plain, tools}. Tools cases apply only to OpenAI-compatible providers; the Anthropic adapter's lack of tools mapping is asserted declaratively instead. These cases issue small paid requests against live upstreams — they are a compatibility smoke, **not** a production validation claim, and are never run in default CI.

### Docker restart / migration smoke

```bash
python scripts/restart_migration_smoke.py --build
```

Boots the built image against a clean temporary Docker volume and checks (1) a database created with the v0.2.0 schema migrates additively with rows intact, and (2) a panel-created API key and usage history survive `docker restart`. Requires a working Docker daemon. CI runs this smoke as part of the docker job. It is a packaged-defaults smoke test, not a production validation claim.

### Reproducibility

Direct dependencies are exact-pinned in `requirements.txt` (see the header comment for the refresh procedure); the Docker base image is digest-pinned in `Dockerfile`, so image contents vary only with those pins. Transitive dependencies are not hash-locked.

CI workflow: [`.github/workflows/ci.yml`](./.github/workflows/ci.yml) (Python 3.11/3.12; ruff and mypy as hard gates; pytest coverage gate; integration lane verified double-gated; Docker build + `/health` smoke + restart/migration smoke).

## Project layout

```text
app/                 gateway code
tests/               pytest (unit + opt-in integration/)
scripts/             benchmarks, client examples, release audit, Docker smoke
Dockerfile           digest-pinned base image
docker-compose.yml
.env.example
```

## Single-node operations

See [docs/OPERATIONS.md](./docs/OPERATIONS.md) for production single-node guidance (admin token, SQLite volume, health probes, restart policy, Prometheus). **Do not** run multiple replicas against one SQLite file expecting shared rate-limit or circuit state.

## Limitations

- **OpenAI compatibility is limited to Chat Completions (JSON + SSE) and the Models list** — see [Compatibility scope](#compatibility-scope); no other OpenAI endpoints are implemented
- Rate limiter and circuit breakers are in-memory (not shared across replicas)
- SQLite is a single-node store; WAL is enabled but there is no multi-replica coordination
- Multi-replica mode is intentionally rejected at configuration time (`LLM_ROUTER_REPLICA_COUNT != 1` or `LLM_ROUTER_DEPLOYMENT_MODE != single-node`); do not scale the container until a shared state adapter is implemented
- `providers.weight` / `api_key_enc` columns are **reserved / unused** in this release — failover order is `LLM_ROUTER_PROVIDER_ORDER` among prefix-compatible providers; upstream secrets come from environment variables
- The Anthropic adapter does not map `tools` / `tool_choice` / `response_format`; requests carrying them fail over to tool-capable providers instead (see [Compatibility scope](#compatibility-scope))
- No billing product / multi-tenant RBAC beyond API keys
- Streaming usage: when the upstream SSE includes a usage-bearing chunk, tokens are recorded as `accounting_status=actual`. If usage cannot be observed, the ledger row is marked `accounting_status=unavailable` and cost is not invented (no synthetic token counts).
- No production-scale validation has been performed; Docker/CI smokes cover packaged defaults only

## Release notes

- Current line: [RELEASE_NOTES_v0.3.md](./RELEASE_NOTES_v0.3.md) (0.3.x industrial single-node)

## Contributing / Security

- Contributing guide: [CONTRIBUTING.md](./CONTRIBUTING.md)
- Vulnerability reporting: [SECURITY.md](./SECURITY.md)

## License

MIT — see [LICENSE](./LICENSE).
