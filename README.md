# Envoy AI Gateway Memory PoC

Proof of concept that adds **conversation memory at the gateway layer**: clients send only the newest message, and an Envoy external processor (ext_proc) attached to [Envoy AI Gateway](https://aigateway.envoyproxy.io/) loads the session history from Redis, merges it into the OpenAI-style request, and stores the assistant reply afterwards. The LLM backend stays stateless and the client does not manage history.

Runs locally on a [kind](https://kind.sigs.k8s.io/) cluster with Envoy Gateway `v1.6.2` and Envoy AI Gateway `v0.5.0`.

> Detailed write-ups (in Korean): [MIGRATION_GUIDE.md](MIGRATION_GUIDE.md) (AI Gateway v0.4 → v0.5 notes and verification log), [ARCHITECTURE_DIAGRAMS.md](ARCHITECTURE_DIAGRAMS.md) (8 Mermaid diagrams), [SCENARIO.md](SCENARIO.md) (example business scenario).

## How it works

```mermaid
sequenceDiagram
    participant C as Client (demo-client/chat.py)
    participant G as Envoy AI Gateway
    participant X as memory-extproc (gRPC :50051)
    participant R as Redis
    participant L as LLM backend (OpenRouter / Ollama)

    C->>G: POST /v1/chat/completions<br/>x-session-id, x-tenant-id, newest message only
    G->>X: request headers + buffered body
    X->>R: GET memory:session:{id}
    X->>R: SETEX history + new messages
    X-->>G: body replaced with history + new messages
    G->>L: forward (stream=false, max_tokens forced by bodyMutation)
    L-->>G: chat.completion JSON
    G->>X: response body (streamed chunks)
    X->>R: SETEX history + assistant reply
    G-->>C: response
```

| Component | Path | Role |
|-----------|------|------|
| Memory ext_proc | [`extproc/server.py`](extproc/server.py) | gRPC `ExternalProcessor`. Rejects requests without `x-session-id` (HTTP 400), merges stored history into `messages`, saves request and assistant messages to Redis, skips saving SSE/streamed responses. Redis failures are logged and the request continues without memory. |
| Memory service | [`memory-service/main.py`](memory-service/main.py) | FastAPI REST API over the same Redis keys, used for management (list/read/clear sessions, set a system prompt, read TTL). Swagger UI at `/docs`. |
| Gateway config | [`k8s/`](k8s/) | Redis, `Gateway`, OpenRouter and Ollama `AIServiceBackend`s, `AIGatewayRoute` (routing by `x-ai-eg-model`), token-based global rate limits per `x-tenant-id`, and the `EnvoyExtensionPolicy` that attaches the ext_proc (request body `Buffered`, response body `Streamed`). |
| Demo client | [`demo-client/chat.py`](demo-client/chat.py) | Interactive CLI. Commands: `/clear`, `/history`, `/system <prompt>`, `/session`, `/quit`. |
| Test helpers | [`tests/`](tests/) | Unit tests for the ext_proc helpers, plus a mock LLM and an OpenRouter proxy deployment used during manual verification. |

Both services use the Redis key `memory:session:<session_id>` (JSON array of messages, trimmed to the newest `MAX_HISTORY_LENGTH`, expiring after the TTL).

## Requirements

- Docker, `kind`, `kubectl`, `helm` (Windows: [`scripts/install-tools.ps1`](scripts/install-tools.ps1) installs kind and helm via winget)
- A checkout of [envoyproxy/ai-gateway](https://github.com/envoyproxy/ai-gateway) **next to this repository** as `../ai-gateway`: `setup.sh` reads `../ai-gateway/manifests/envoy-gateway-values.yaml`
- `OPENROUTER_API_KEY` for the OpenRouter backend (optional; without it only the Ollama backend works). `setup.sh` also reads it from a `.env` file in this directory or its parent.
- Optional: [Ollama](https://ollama.com/) on the host with `llama3.2`, reached from the cluster at `host.docker.internal:11434`
- Python with `httpx` for the demo client

## Quick start

```bash
# 1. Create the kind cluster, install Envoy Gateway + AI Gateway, build/load images, apply manifests.
#    Also starts port-forwards: gateway -> localhost:8080, memory service -> localhost:8081
OPENROUTER_API_KEY=sk-or-... bash scripts/setup.sh

# 2. Chat (in a new terminal)
pip install httpx
python demo-client/chat.py                      # OpenRouter (google/gemma-3-4b-it:free)
python demo-client/chat.py --backend ollama     # local Ollama
python demo-client/chat.py --session <id>       # resume a session

# Restart port-forwards if the setup terminal was closed
bash scripts/port-forward.sh

# 3. Delete the cluster
bash scripts/teardown.sh
```

Raw request through the gateway:

```bash
curl http://localhost:8080/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -H 'x-ai-eg-model: google/gemma-3-4b-it:free' \
  -H 'x-session-id: demo-1' \
  -H 'x-tenant-id: demo' \
  -d '{"model":"google/gemma-3-4b-it:free","messages":[{"role":"user","content":"My name is Sam."}]}'

curl http://localhost:8081/sessions/demo-1     # stored history
```

## Configuration

ext_proc (`k8s/06-extproc.yaml`):

| Variable | Default | |
|----------|---------|--|
| `REDIS_HOST` / `REDIS_PORT` / `REDIS_PASSWORD` | `redis.redis-system.svc.cluster.local` / `6379` / empty | Redis connection |
| `REDIS_TLS_ENABLED`, `REDIS_TLS_CA_CERT_PATH`, `REDIS_TLS_CHECK_HOSTNAME` | `false`, empty, `true` | Optional TLS to Redis |
| `MEMORY_TTL_SECONDS` | `3600` | Session expiry |
| `MAX_HISTORY_LENGTH` | `20` | Messages kept per session |

Memory service (`k8s/05-memory-service.yaml`): `REDIS_URL` (default `redis://localhost:6379`), `MAX_HISTORY_LENGTH` (`20`), `SESSION_TTL_SECONDS` (`3600`).

Request headers: `x-session-id` (required, memory key), `x-ai-eg-model` (routing: `ollama/*` → Ollama, anything else → OpenRouter), `x-tenant-id` (rate-limit bucket).

## Tests

```bash
pip install -r memory-service/requirements.txt pytest httpx fakeredis
pytest tests/unit -v
```

`test_processor.py` covers the ext_proc helpers (history truncation, header and response JSON parsing, SSE detection, Redis TLS options and failure handling) without the Envoy protobuf modules; `test_memory_service.py` exercises the memory-service REST API against fakeredis. Neither needs a running Redis. End-to-end behaviour through the gateway was verified manually on kind (see MIGRATION_GUIDE.md).

## Limitations

This is a PoC, not production code:

- **No session ownership:** `x-session-id` is trusted as sent. Anyone who knows a session ID can read or append to it, and the memory service API has no authentication.
- Every request through the gateway must carry `x-session-id`, or it is rejected with 400.
- Streaming (SSE) responses are not saved to memory; the backends force `stream=false`.
- History is trimmed by message count, not by tokens, so long histories can still exceed a model's context window.
- The ext_proc logs full request bodies, and talks to Envoy over plaintext gRPC.
- `GET /sessions` uses Redis `KEYS`, which does not scale to large keyspaces.
- Images use `imagePullPolicy: Never` and are loaded into kind; there is no registry or Helm chart for other clusters.
- The two services pin different `redis` client majors (`7.4.0` in extproc, `5.2.1` in memory-service).
- Pinned to Envoy Gateway `v1.6.2` / AI Gateway `v0.5.0`; AI Gateway's CRDs (`v1alpha1`) may change in later releases.
