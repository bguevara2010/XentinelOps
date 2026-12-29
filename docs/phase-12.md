# Phase 12 · Operator workspace

Open the existing `/console` route to sign in with one of the local demo
credentials. The credential stays in page memory. The workspace lists recent
incident checkpoints and links to the service dashboard, LLMOps, Jaeger and
Argo CD. Select an incident to inspect evidence, RCA and per-incident model
usage. The existing reviewer workflow still handles approvals and draft PRs.

The assistant uses three explicit sources.

| Source | Result |
| --- | --- |
| Incident history | Answers a question from the selected incident's saved evidence. |
| Live application metrics | Reads request volume, 5xx percentage and p95 latency over five minutes from fixed Prometheus queries. |
| Live Kubernetes workloads | Uses the existing A2A client to check the desired, ready and available replicas of orders or inventory. |

Start OPA with the updated policy, then use the credential and API startup
blocks from [the demo guide](demo.md). For a local rehearsal, keep the simulated
evidence and use an existing incident or create one using the guide's API
example. The console uses the same approval credentials file as the original
incident detail. Restart OPA if it is still serving the previous policy.

For live application metrics, forward Prometheus and set the server-side URL
before starting the API.

```bash
kubectl --context kind-xentinelops -n xentinelops-demo port-forward \
  --address 127.0.0.1 svc/prometheus 19090:9090
```

Set `XENTINELOPS_CONSOLE_PROMETHEUS_URL=http://127.0.0.1:19090` for Uvicorn.
For live Kubernetes, follow the [kagent setup](phase-04.md) and
[run the API in A2A mode](phase-05.md) against its configured agent endpoint.
The initial workload scope is orders and inventory. Missing sources report
their availability in the workspace. The console preserves the distinction
between a saved incident and a live observation.

Phase 13 is the optional MLOps extension.

## Operations workspace demo

Use the previous Uvicorn command on `127.0.0.1` and add:

```bash
export XENTINELOPS_DEMO_LOGIN=true
export XENTINELOPS_CONSOLE_DRAFT_PR=true
export XENTINELOPS_GITHUB_PUBLISH_TOKEN_FILE=/absolute/path/to/github-publisher.token
export XENTINELOPS_CONSOLE_CLOUD_BEDROCK=true
export XENTINELOPS_ENABLE_KNOWLEDGE=true
```

Restart OPA after updating its policy. Sign in locally as `admin` with password
`admin`. Keep this demo process bound to loopback. Existing bearer credentials
continue to work on the API. Do not use the demo credentials for a shared deployment.

The token meter shows measured model input/output tokens accumulated in the active
incident database, excluding simulated calls and embedding work. Cloud guidance
uses Ollama first. An unavailable model or an explicit UNKNOWN result can route an
AWS/cloud question to Bedrock using the configured Bedrock profile, region and model.
The Bedrock advice path uses a separate daily UTC output budget with the configured
incident output limit and reserves up to 128 tokens per call.

Infrastructure requests support `Scale inventory to two replicas`. Prepare the
change, review its diff and select **Publish draft PR**. This creates an unapproved
draft in the configured GitHub repository. It does not merge, apply, or approve
the change. The link is recorded with the related case and survives a reload.
The separate independent approval workflow remains available.

Create incidents with **Report incident**. **Older** pages through past records.
Select an incident to view its lifecycle, evidence, RCA and related GitHub drafts.

Start PostgreSQL/pgvector and load the RAG schema before using **Knowledge base**:

```bash
sudo docker compose -f infra/rag/compose.yaml up -d
OLLAMA_HOST=172.18.0.1:11434 .tools/ollama/bin/ollama pull all-minilm:22m
XENTINELOPS_OLLAMA_URL=http://172.18.0.1:11434 .venv/bin/python -m xentinelops_rag load
```

**Index policy** adds or replaces the policy with the same title. Search checks the
same vector index used by incident retrieval. Existing incidents retain the
references saved during their investigation. To index a newly approved RCA, run
the existing load command again. Policy entries submitted through the console
are retained when runbooks and approved RCAs are reloaded.

### Slack investigation feedback

The bot acknowledges valid commands and posts a private progress message before
calling the incident API. The result links to the existing XentinelOps incident
as the follow-up ticket and shows whether that ticket is open or closed. The
operator can open the incident from the console link after signing in. For the
local demo, the link uses the same API URL configured for the Slack bot.
