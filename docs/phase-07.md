# Phase 07 local runbook retrieval

The dedicated Docker Compose project `xentinelops-rag` runs PostgreSQL 17 with pgvector 0.8.1. It publishes PostgreSQL only at `127.0.0.1:15432` and stores data in the named volume `xentinelops-rag_rag-data`. This database is separate from kagent's PostgreSQL. The default database password is for local development. Set `XENTINELOPS_RAG_DB_PASSWORD` before initializing a new volume to use a different one.

## Start the services

From the repository root, use a shell with Docker access. Start Ollama in another terminal if needed.

```bash
docker compose -f infra/rag/compose.yaml up -d --wait
.venv/bin/python -m pip install -r requirements-rag.txt
OLLAMA_MODELS="$PWD/.tools/ollama-models" OLLAMA_HOST=127.0.0.1:11434 \
  .tools/ollama/bin/ollama serve
```

Pull the embedding model and verify the vector dimension.

```bash
.tools/ollama/bin/ollama pull all-minilm:22m
curl -fsS http://127.0.0.1:11434/api/embed \
  -H 'Content-Type: application/json' \
  -d '{"model":"all-minilm:22m","input":"inventory availability"}' |
  jq -e '.embeddings[0] | length == 384'
```

Ollama returned 384 dimensions before the table was defined as `vector(384)`. Each level-two runbook section becomes one chunk with a title, path, section, body, and embedding. The embedding includes the title and section heading. The loader scans Markdown files under `docs/runbooks/` and updates the entire index in one transaction. A removed file or heading is deleted from the index on the next successful load. Retrieval uses exact cosine distance with pgvector's `<=>` operator and returns the top three chunks with reference metadata. [pgvector documentation](https://github.com/pgvector/pgvector)

## Load and search

```bash
.venv/bin/python -m xentinelops_rag load
.venv/bin/python -m xentinelops_rag load
.venv/bin/python -m xentinelops_rag search 'Why does orders return HTTP 502 when querying inventory?'
.venv/bin/python -m xentinelops_rag search 'How do I check available ready and desired inventory Deployment replicas?'
make check
```

In the initial single-runbook test, both loads reported four stored chunks. PostgreSQL confirmed four rows and 384 dimensions for every stored vector. The HTTP 502 query ranked **Confirm the HTTP symptom** first (0.735), followed by **Correlate request logs and traces** (0.728) and **Confirm recovery** (0.625). The availability query ranked **Check inventory Deployment availability** first (0.608), followed by **Confirm recovery** (0.457) and **Correlate request logs and traces** (0.423). All fragments came from [Orders HTTP 502 when querying inventory](runbooks/orders-inventory-502.md). `make check` passed.

## Optional incident knowledge retrieval

Start PostgreSQL and Ollama and load the runbook as above. Enable retrieval in the incident API process.

```bash
XENTINELOPS_ENABLE_KNOWLEDGE=true XENTINELOPS_EVIDENCE_MODE=simulated \
  .venv/bin/python -m uvicorn xentinelops_incidents:app --host 127.0.0.1 --port 18086
```

```bash
incident=$(curl -fsS http://127.0.0.1:18086/incidents \
  -H 'Content-Type: application/json' \
  -d '{"report":"orders devuelve HTTP 502 al consultar inventory"}')
id=$(jq -er .incident_id <<< "$incident")
curl -fsS "http://127.0.0.1:18086/incidents/$id" | jq .knowledge_context
```

For an identified service, the retrieval node searches using the report and service name before collecting evidence. The checkpoint stores up to three fragments with text, title, path, section, and cosine score. Lookup status is `found`, `disabled`, `no_results`, or `failed`. All four outcomes continue to evidence collection. Reports without an identified service retain the `needs_context` route. Runbook text is kept in `knowledge_context` and the diagnosis continues to use the existing evidence path. GET reads the checkpoint.

The FastAPI test used live Ollama and pgvector with a simulated diagnosis. Incident `13a0366b-ddc4-416c-857b-e9b1876b2dda` returned **Confirm the HTTP symptom** (0.714), **Correlate request logs and traces** (0.665), and **Confirm recovery** (0.606). A fresh API lifespan retrieved the same response from SQLite with the lookup replaced by a failing stub, confirming GET used the saved references. Separate simulated tests verified that failed and empty searches preserve the completed mock diagnosis.

```bash
.venv/bin/python -m unittest discover -s tests -p test_incident_knowledge.py -v
make check
```

## Load and refresh the runbook collection

Add or edit a Markdown file under `docs/runbooks/`. Use its first line as the title and a unique `##` heading for each nonempty section. Reload after editing, renaming, or removing a section or file.

```bash
.venv/bin/python -m xentinelops_rag load
.venv/bin/python -m xentinelops_rag load
.venv/bin/python -m xentinelops_rag search 'Why does orders return HTTP 502 when querying inventory?'
.venv/bin/python -m xentinelops_rag search 'How do I investigate inventory latency and the one-second demo-slow delay?'
make check
```

The two runbooks produced seven unique chunks on both loads. The HTTP 502 query ranked **Confirm the HTTP symptom** first (0.735) in `docs/runbooks/orders-inventory-502.md`. The latency query ranked **Measure inventory latency and compare a control** first (0.786) in `docs/runbooks/inventory-latency.md`.

A separate verification used real Ollama and pgvector with a temporary copy of the runbooks and an isolated PostgreSQL schema. Editing one section changed its stored text and vector while the total remained seven. An injected failure on the second file preserved the prior text and vectors. Removing a section reduced the total to six, and removing its file reduced the total to four. The main index retained all seven chunks. `make check` passed.

## Close an incident and draft an RCA

Run the incident API with `XENTINELOPS_CHECKPOINT_DB` pointing to the existing SQLite file. Submit the actual resolution timestamp with a timezone, the action taken, how recovery was verified, and whether this is a laboratory incident. Include `confirmed_cause` only when an operator has established the cause. When omitted, the closure records the cause as `unverified`.

```bash
curl -fsS "http://127.0.0.1:18086/incidents/$incident_id/close" \
  -H 'Content-Type: application/json' --data-binary @closure-request.json |
  jq -r .rca_markdown
curl -fsS "http://127.0.0.1:18086/incidents/$incident_id" | jq -r .rca_markdown
```

For the request file, use this shape with the incident's verified closure details.

```json
{
  "resolved_at": "2026-12-16T17:16:03Z",
  "action": "Restored the original inventory configuration.",
  "recovery_verification": "Orders returned HTTP 200 for demo-500 after rollout.",
  "laboratory": true
}
```

The endpoint records the closure separately from the LangGraph execution status. It writes the closure and Markdown draft to the same checkpoint. A repeated request with equivalent data returns the saved draft, and different closure data returns HTTP 409. Incidents with pending workflow nodes must finish before closure. The draft labels laboratory incidents and simulated evidence and renders the observations saved in SQLite.

The closeout check used a SQLite backup of laboratory incident `13a0366b-ddc4-416c-857b-e9b1876b2dda`. The draft identified the simulated `orders-upstream` fixture, kept the cause unverified, and recorded the related Phase 06 laboratory recovery as operator context. After reopening SQLite, both GET and the repeated close returned the identical stored Markdown and preserved the original workflow status and diagnosis.

```bash
.venv/bin/python -m unittest discover -s tests -p test_incident_closure.py -v
```

## Approve and index an RCA

Approve the saved draft explicitly after closing the incident.

```bash
curl -fsS -X POST "http://127.0.0.1:18086/incidents/$incident_id/rca/approve" |
  jq .rca_approval
.venv/bin/python -m xentinelops_rag load
```

The API saves the approval timestamp in SQLite before exporting the stored draft to `docs/rca/<incident_id>.md`. Repeating approval reuses the original timestamp and path. Retry the approval endpoint if export fails. Retry the loader if indexing fails. The approval is independent of the PostgreSQL index transaction.

The export carries its approval metadata, including the incident date, resolution date, action, and laboratory and simulation flags. The loader skips Markdown drafts without the approval marker and indexes each approved RCA as one fragment. Search results distinguish `runbook` from `rca`. The RCA result includes its document path and incident metadata. The incident workflow saves that result in `knowledge_context` as historical context and uses its own evidence for diagnosis.

The saved laboratory draft for incident `13a0366b-ddc4-416c-857b-e9b1876b2dda` was absent from the index before approval, even when a copy of the draft was placed in the export directory. After approval, an injected index timeout left the approval intact. Two successful loads stored eight fragments in total, including one RCA. A new incident, `e5eb257a-cd12-4be2-9f40-a9e1e3221276`, retrieved the approved RCA with the historical incident ID, date, action, and laboratory flags. Its mock diagnosis used its own simulated `orders-upstream` evidence.

## Reproduce the approved laboratory example

The repository includes the [reviewed, approved laboratory RCA](rca/13a0366b-ddc4-416c-857b-e9b1876b2dda.md). Its approval metadata and visible report retain the laboratory and simulated-evidence flags. The earlier sections show how to add or edit runbooks, reload the corpus, and close and approve new incidents. The bundled RCA can be loaded directly as a reproducible example.

With pgvector, Ollama, and the simulated incident API with knowledge retrieval enabled, run the following from the repository root. Repeat the load command after an indexing failure. The approved Markdown remains available for retry.

```bash
.venv/bin/python -m xentinelops_rag load
incident=$(curl -fsS http://127.0.0.1:18086/incidents \
  -H 'Content-Type: application/json' \
  -d '{"report":"orders devuelve HTTP 502 al consultar inventory"}')
id=$(jq -er .incident_id <<< "$incident")
curl -fsS "http://127.0.0.1:18086/incidents/$id" |
  jq '.knowledge_context.fragments[] | select(.source_type == "rca") | {path, rca}'
```

The saved test response for incident `e5eb257a-cd12-4be2-9f40-a9e1e3221276` returned the RCA for incident `13a0366b-ddc4-416c-857b-e9b1876b2dda`, opened December 16, 2026 at 16:59:22 UTC. The response retained the recorded action, document path, and both flags. Its workflow completed with the mock diagnosis based on its own simulated evidence.
