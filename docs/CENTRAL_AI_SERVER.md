# Central AI server (Ollama + Qwen)

MEDNEXUS uses the existing Qwen 2.5 model through Ollama. Ollama runs on **one central hospital
server**, never on users' computers. Doctors, nurses, reception, analysts, patients and the Super Admin
only need a browser: every natural-language question goes browser → MEDNEXUS backend → central Ollama
→ backend (validation, read-only execution) → browser. The browser never contacts Ollama.

```
 browsers ──HTTPS──▶ MEDNEXUS backend (FastAPI) ──private network──▶ AI server: Ollama + qwen2.5:3b
                                        │
                                        └── SQLite hospital DB (read-only) + application DB
```

## 1. AI server

```bash
# on the AI server (Linux shown; Windows: set OLLAMA_HOST as a system environment variable)
ollama pull qwen2.5:3b
# listen on the server's private interface only, not 0.0.0.0 on a public NIC
OLLAMA_HOST=10.0.5.20:11434 OLLAMA_KEEP_ALIVE=30m OLLAMA_NUM_PARALLEL=2 ollama serve
```

Firewall: allow TCP 11434 **only from the MEDNEXUS backend host**; deny everything else. Ollama has no
authentication of its own — if the backend and the AI server are not on a trusted segment, put a
reverse proxy (nginx/Caddy) in front of Ollama that requires a bearer token and set
`MEDNEXUS_OLLAMA_API_KEY` on the backend.

## 2. MEDNEXUS backend

```
MEDNEXUS_OLLAMA_URL=http://10.0.5.20:11434
MEDNEXUS_OLLAMA_MODEL=qwen2.5:3b
MEDNEXUS_OLLAMA_MAX_CONCURRENCY=2
MEDNEXUS_OLLAMA_QUEUE_TIMEOUT_SECONDS=30
MEDNEXUS_OLLAMA_REQUIRE_PRIVATE=true
```

* A URL that resolves to a public IP address is refused (the model is reported unavailable) while
  `MEDNEXUS_OLLAMA_REQUIRE_PRIVATE=true`.
* The Super Admin can check the service at `GET /api/admin/ai-service`; `python -m app.cli status`
  shows the same from the server.

## 3. Behaviour under load and failures

| Situation | What happens |
|---|---|
| Many users ask at once | Each question is an independent request; at most `MAX_CONCURRENCY` run on the model at the same time, the rest wait up to `QUEUE_TIMEOUT_SECONDS`. Results can never be mixed between users. |
| Model still loading on the server (HTTP 503 / "loading") | Retried up to `LOAD_RETRIES` times with back-off. |
| AI server down, unreachable or slow | The request fails fast and the question is answered by the built-in rule engine; the response says the fallback was used. |
| All slots busy past the queue timeout | Answered by the rule engine, flagged as fallback. |

Nothing else changed: prompts, SQL validation, read-only execution, RBAC and the results display are
the same as before.
