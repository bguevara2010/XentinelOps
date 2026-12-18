# Project status

## Phase 00 · Verification complete

| Check | Result |
| --- | --- |
| Workspace write | Passed. Created, read, and removed a temporary file in the repository. |
| Local bootstrap | Passed with the existing Python environment and in a clean test directory. |
| Make targets | `make bootstrap` and `make check` passed on the development host. |
| Ollama CPU inference | Passed. `qwen2.5:1.5b` returned `READY` and `ollama ps` reported `100% CPU`. |
| Docker and Compose | Passed. As `bguevara` with the `docker` group active, `docker info`, `docker ps`, and `docker compose version` exited successfully. |
| Git fetch | Passed. `git fetch origin` succeeded as `bguevara`. Local `main` and the refreshed `origin/main` both point to `927ad9d`. |
| Change review | The working-tree diff was reviewed and passed whitespace checks. |

See the [Phase 00 verification guide](docs/phase-00.md) for commands and observed results.

## Phase 01 · Verification complete

| Check | Result |
| --- | --- |
| kind cluster | Successfully recreated `kind-xentinelops`. The Kubernetes v1.35.0 control-plane node was Ready. |
| CoreDNS | 2/2 replicas ready. BusyBox resolved the Nginx Service by name. |
| NetworkPolicy smoke test | HTTP returned 200 before the policy, timed out with the policy active, and returned 200 after removal. |
| Cilium connectivity | 79 tests passed across 307 actions. The suite skipped 59 tests and 1 scenario and disabled automated Hubble flow validation. |
| Manual Hubble observation | Relay was healthy. Observed forwarded TCP traffic and policy-denied drops during the smoke test. |

See the [Phase 01 verification guide](docs/phase-01.md) for the manifests, commands, and observed results.

## Phase 02 · Verification complete

| Check | Result |
| --- | --- |
| Demo deployment | Orders, inventory, Jaeger, Prometheus, Alertmanager, and Grafana each reached 1/1 ready replicas in `kind-xentinelops`. |
| Observability | Prometheus scraped both services. Grafana automatically provisioned the dashboard and returned data for request rate, HTTP 5xx percentage, and p95 latency. JSON logs and all three distributed HTTP spans shared a trace ID. |
| Controlled HTTP 500 | Inventory returned 500 and orders returned 502 for `demo-500`. `InventoryHighErrorRate` fired at an observed 96.25% 5xx ratio and reached the local Alertmanager receiver. After recovery the one-minute 5xx increase was zero, Prometheus was inactive, and Alertmanager returned no matching alert. |
| Controlled latency | The Prometheus inventory mean for `demo-slow` went from 3.875 ms to 1,004.503 ms and back to 4.105 ms. The normal control SKU stayed below 5 ms in inventory. |
| Inventory scale-down | With zero ready inventory endpoints, orders returned 502 and the HTTPX span recorded a connection refusal. Restoring the original replica returned orders to HTTP 200. |
| Final health and resources | Both fault switches were false, inventory had its original replica, and all four orders test requests returned HTTP 200. See the guide for the closing resource snapshot and the earlier Grafana verification sample. |

See the [Phase 02 guide](docs/phase-02.md) for deployment, local UI access, incident commands, trace IDs, and recovery evidence.

## Phase 03 · Verification complete

| Check | Result |
| --- | --- |
| CLI provider selection | Mock is the default. Ollama and Bedrock require explicit selection. |
| Local inference | Ollama returned `READY` with `qwen2.5:1.5b` and reported 36 prompt tokens and 2 output tokens. |
| Bedrock Nova Micro | A single live Converse call using the `xentinelops-personal` SSO role returned `READY` with 8 prompt tokens and 3 output tokens. Python measured 1,940.021 ms. |
| Bedrock Haiku 5.5 | Account access was reported blocked even though the agreement status showed `AVAILABLE`. |
| Offline verification | Seven simulated Bedrock tests, CLI selection and limit checks, and `make check` passed. |

See the [Phase 03 guide](docs/phase-03.md) for commands, observed results, and the scope of the request limits.

## Phase 04 · Verification complete

| Check | Result |
| --- | --- |
| kagent installation | Both Helm releases deployed at `0.10.7` in `kind-xentinelops`. PostgreSQL, controller, and UI reached 1/1, and the PostgreSQL PVC was Bound. |
| Permission checks | The controller's administrative permissions are scoped to `kagent`. Its identity could neither read Secrets nor modify or scale Deployments in `xentinelops-demo`. The separate MCP identity could get only the named orders and inventory Deployments and could not read Secrets, list Deployments, or modify or scale them. |
| Local investigation | The single agent used bridge-only Ollama with `qwen2.5:1.5b` and the sole tool `get_deployment_health`. The first incident attempt returned text without an MCP invocation and was excluded as tool evidence. The repeated question produced a verified invocation. |
| Fault and recovery | Inventory available replicas went from 1 to 0 to 1 while one replica remained desired. Orders returned HTTP 200, 502, and 200 for `demo-001`. MCP results matched Kubernetes during the fault and after the original Deployment spec was restored. |

See the [Phase 04 guide](docs/phase-04.md) for the install commands, RBAC checks, A2A task IDs, and restoration evidence.

## Phase 05 · Verification complete

| Check | Result |
| --- | --- |
| Incident orchestration | FastAPI and LangGraph completed simulated investigations and resumed a paused run from SQLite after an API restart. |
| Evidence and diagnosis | Live A2A evidence matched Kubernetes. Verified MCP counts produced deterministic findings. Unverified evidence retained its rejection reason. |
| Live fallback and recovery | An A2A connection error triggered direct MCP and one Nova Micro attempt. Direct MCP verified 1 desired, 1 ready, and 1 available inventory replica. GET recovered the completed result from SQLite. |
| Summary quality | Nova Micro reported 119 input tokens and 64 output tokens. The summary was truncated and incorrectly began expanding MCP as “Master Control”. The verified diagnosis was stored separately. |
| Review checks | All 19 offline tests, `make check`, and `git diff --check` passed. |

See the [Phase 05 guide](docs/phase-05.md) for configuration, checkpoint recovery, and the live incident ID.

## Phase 06 · Verification complete

| Check | Result |
| --- | --- |
| Alertmanager ingestion | The webhook deduplicated firing alerts by fingerprint and UTC start time across repeat deliveries and API restarts. A retry recovered the reserved ID after a failure before checkpoint creation. Resolved alerts created no incident. |
| Live inventory incident | Repeated firing deliveries reused one incident ID. Orders returned HTTP 502 during the controlled fault and HTTP 200 after recovery. The resolved delivery returned a null incident ID, and the Alertmanager timing was restored. |
| Slack | The Socket Mode command passed offline handler tests. The live webhook test recorded one confirmed Slack publication for two firing deliveries. |
| GitHub correlation | The live lookup saved two commits from `main` in the 24-hour window ending at the alert start. The incident retained its diagnosis. |
| Review checks | All 34 tests, `make check`, and `git diff --check` passed. |

See the [Phase 06 guide](docs/phase-06.md) for commands, incident IDs, and verification details.

## Phase 07 · Verification complete

| Check | Result |
| --- | --- |
| Local retrieval | The dedicated pgvector database indexed two runbooks using 384-dimensional Ollama embeddings. HTTP 502 and latency searches ranked the matching runbook first. |
| Index lifecycle | Reloads kept seven unique runbook sections. An edit updated the text and vector. Removed sections and files disappeared, and a mid-load failure preserved the previous index. |
| Incident knowledge | FastAPI saved the retrieved references to SQLite. GET returned the same references after reopening the API. Empty and failed lookups preserved the diagnosis flow. |
| RCA lifecycle | Closed and approved a laboratory incident using its saved draft. An index timeout preserved approval, and repeat loads stored one RCA. A new HTTP 502 incident retrieved the prior RCA with its laboratory and simulation flags and kept its own diagnosis. |

See the [Phase 07 guide](docs/phase-07.md) for reproduction commands and the approved laboratory example.

## Phase 08 · Verification complete

| Check | Result |
| --- | --- |
| RCA approval and audit | The API returned 401 without a valid credential and 403 for the viewer. The reviewer approved the saved draft. SQLite retained the reviewer, approval time, draft SHA-256, and authorization decisions. |
| Incident console | The authenticated console displayed saved evidence, diagnosis, references, and the RCA draft. The read-only chat cited stored sources, reported insufficient evidence when appropriate, and denied and audited an attempt to scale inventory. Approval and verified publication in RAG are displayed separately. |
| OPA | Versioned Rego governed console reads, chat, and RCA approval. Denied decisions were audited. An unavailable OPA returned HTTP 503 before the protected operation ran. |
| Cilium | The investigator reached the MCP service and Hubble recorded a policy drop for the unauthorized pod. The MCP identity could read only the named workloads in the tested scope. The lab overlay allows the agentgateway workload to reach the same MCP port. |
| LangGraph gateway fallback | Two incidents recovered matching 1/1/1 inventory counts after an A2A connection failure, with a JWT file replacement between requests in one Uvicorn process. An incorrect audience returned HTTP 401 at the gateway and produced no MCP call or summary attempt. |
| Active route and rotation limits | kagent discovery and investigation still use the direct MCP Service. The controller discovered the tool through the TLS lab gateway using a temporary static Secret. Neither the controller nor the investigator can attach a projected JWT file to MCP requests in 0.10.7. LangGraph retains direct MCP as the default and can opt into the verified HTTPS gateway route. |
| Review checks | All 40 tests, `make check`, and `git diff --check` passed. |

See the [Phase 08 guide](docs/phase-08.md) for the access checks, gateway evidence, and the separate rotation limits for the controller and investigator.

## Phase 09 · Verification complete

| Check | Result |
| --- | --- |
| Controlled preview | The authenticated console recorded a typed request to scale only `xentinelops-demo/inventory` from one to two replicas. The preview was recovered from SQLite after an API restart. |
| Independent approval | OPA required a second reviewer. The server verified the base SHA, diff fingerprint, and replica-only change. Self-approval and incorrect fingerprints were rejected, and an advanced base marked a proposal stale. |
| Draft publication | SQLite recorded `lab-requester`, approval by `lab-approver`, and the resulting [PR #10](https://github.com/bguevara2010/XentinelOps/pull/10). Simulated GitHub tests verified reconciliation after lost responses to branch and PR creation. |
| Manual rollout and rollback | Argo CD synchronized the PR #10 merge `bc6e25b`. Prometheus observed 2 desired and 2 available inventory replicas. After [revert PR #11](https://github.com/bguevara2010/XentinelOps/pull/11), Argo CD synchronized `8c3acc4` and inventory returned to 1 desired and 1 available. The Application was Synced and Healthy at close. |
| Review checks | All 46 tests, `make check`, and the staged whitespace check passed. |

See the [Phase 09 guide](docs/phase-09.md) for the request and approval records, synchronized revisions, and observation times.

## Phase 10 · Verification complete

| Check | Result |
| --- | --- |
| Durable model usage | SQLite records the Bedrock fallback and Ollama console-chat attempts, reported tokens, latency, and outcomes. Unknown counts remain null and reopening an incident does not invoke a model. |
| Output-token budget | Ollama and Bedrock share an output-token budget per incident. Atomic reservations prevent concurrent overspending, and unconfirmed usage keeps its reservation. The Bedrock fallback retains one attempt per incident. |
| Resilience | The local A2A breaker skips calls during the cooldown and permits one recovery probe per process. Direct MCP can provide verified evidence when fallback is enabled. The evaluation matrix covers verified evidence, A2A and MCP failures, summary failures, simulation, and budget blocks. |
| Observability | Prometheus records attempts, outcomes, reported tokens, latency, budget blocks, breaker activity, and estimated Bedrock cost for the active SQLite database. Jaeger captured a single trace across A2A, direct MCP, and inference. |
| Estimated cost dashboard | Grafana rendered the four top cards in XentinelOps LLMOps. The tariff-linked SQLite copy showed USD 0.000013055 for the recorded Nova Micro call, with zero incomplete-cost calls and no new inference during verification. |
| Review checks | The eight evaluation cases, all 61 tests, and `make check` passed. |

See the [Phase 10 guide](docs/phase-10.md) for the evidence, the active database cost calculation, and the instructions to open the dashboard.

## Phase 11 · Verification complete

| Check | Result |
| --- | --- |
| Portfolio entry point | The README links to the demo guide, both architecture diagrams, and the interview script. The architecture guide records design decisions and the threat model. |
| Live rehearsal | The read-only preflight checked Kind, OPA, pgvector, and Argo CD. Chrome opened a new simulated incident, cited its saved diagnosis, retrieved an existing laboratory RCA using local embeddings, and generated a pending replica preview from one to two. Inventory's live Deployment spec matched its pre-rehearsal snapshot. |
| Prior evidence | The interview script uses saved evidence for the Slack notification, RCA approval and indexing, Bedrock fallback, and Argo CD rollout through PR #10 and rollback through PR #11. The rehearsal sent no Slack messages, wrote nothing to GitHub, performed no sync, and made no billable model calls. |
| Deployment and production work | The operator provisions and deploys the Kind lab manually and controls external publication and sync. The repository has no Terraform configuration. Production still requires managed identities and rotation, authenticated alert ingress, durable multi-instance state, branch protection, and operational recovery procedures. |
| Review checks | All eight evaluator cases, all 61 tests, and `make check` passed locally. The GitHub Actions workflow is ready for a hosted run once the changes are published. |

See the [demo guide](docs/demo.md), [architecture and deployment notes](docs/architecture.md), and [interview script](docs/demo-script.md).
