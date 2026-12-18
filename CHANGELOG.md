# Changelog

## Unreleased

### Phase 11

- Reworked the README as the portfolio entry point and added the demo guide, architecture diagrams, threat model, and interview script.
- Added a read-only GitHub Actions workflow for the local checks, regression suite, and simulated evaluator.
- Rehearsed the read-only preflight and incident console in Kind. Verified simulated evidence, retrieval of a saved laboratory RCA, and a pending inventory replica preview.
- Recorded the prior Slack, RCA approval, provider fallback, and Argo CD rollout and revert evidence for the presentation. Documented manual deployment, the absence of Terraform configuration, and production work.

### Phase 10

- Persisted direct model usage and enforced a shared output-token budget per incident with atomic reservations and single-attempt Bedrock fallback.
- Added eight offline API evaluation cases and a process-local A2A circuit breaker with a single recovery probe.
- Added Prometheus instrumentation and OpenTelemetry spans for investigation, model usage, budget blocks, and circuit activity.
- Added region-specific tariff snapshots and exact per-incident cost estimates. Published the XentinelOps LLMOps Grafana dashboard with four cumulative Bedrock cost and completeness cards for the active SQLite database.
- Verified the dashboard using the saved Nova Micro call in a temporary SQLite copy. The 117 input and 64 output tokens yielded USD 0.000013055 without a new inference.

### Phase 09

- Added an authenticated infrastructure preview that validates and records a replica-only Git diff for the inventory Deployment.
- Added OPA-authorized approval by a second reviewer and an opt-in GitHub draft publication action with retry reconciliation.
- Added pinned Argo CD manifests and a manual Application scoped to the inventory Deployment and Service in `xentinelops-demo`.
- Verified the live rollout via [PR #10](https://github.com/bguevara2010/XentinelOps/pull/10) at 2/2 inventory replicas and the rollback via [PR #11](https://github.com/bguevara2010/XentinelOps/pull/11) at 1/1. Argo CD was Synced and Healthy on the revert merge.

### Phase 08

- Added reviewer-only RCA approval with an audit trail, approval timestamp, and SHA-256 fingerprint of the saved draft.
- Added the authenticated incident console and source-backed, read-only chat. The console displays RCA approval and verified publication in RAG separately.
- Added OPA rules for console reads, investigation chat, and RCA approval. The API records policy outcomes and reasons and fails closed when OPA is unavailable.
- Scoped MCP ingress with Cilium and verified the authorized investigator path and an unauthorized pod drop with Hubble.
- Verified optional LangGraph fallback through agentgateway over TLS and Streamable HTTP, including JWT file replacement without an API restart and denial of a wrong-audience token.
- Kept kagent discovery and investigation on the direct MCP Service. Documented successful controller discovery through the lab gateway using a static credential and the separate projected-token limitations in both kagent clients.

### Phase 07

- Added a dedicated local pgvector database, Ollama embeddings, and transactional indexing for two operational runbooks.
- Added optional incident knowledge retrieval with checkpointed references and an independent evidence and diagnosis path.
- Added explicit incident closure, deterministic RCA drafts, approval, and Markdown export. Verified that only approved RCA exports enter the index and that repeat loads retain one copy of the laboratory example.

### Phase 06

- Added persistent Alertmanager webhook deduplication with stable incident IDs across retries, concurrent deliveries, and API restarts.
- Added the Slack Socket Mode incident command and optional webhook notifications. A live test confirmed one Slack publication for repeated firing deliveries.
- Added optional read-only GitHub commit correlation on main. A live lookup saved two commits in the alert's 24-hour window and preserved the diagnosis.

### Phase 05

- Added a FastAPI and LangGraph incident workflow with SQLite checkpoints and explicit resume.
- Added verified A2A evidence, deterministic diagnoses, and an opt-in direct MCP fallback with a single reserved summary attempt per incident.
- Verified live fallback and GET recovery. Nova Micro used 119 input and 64 output tokens. The summary was truncated and incorrectly began expanding MCP. Verified replica counts and the deterministic finding were preserved separately.

### Phase 04

- Installed kagent 0.10.7 in Kind with the bundled agents and MCP servers disabled and the controller RBAC scoped to its namespace.
- Added a read-only Deployment health MCP server and a single Ollama-backed investigator. Verified that the tool identity can get only orders and inventory and cannot read Secrets, list Deployments, or mutate or scale them.
- Recorded a controlled inventory readiness incident and recovery. Available replicas went from 1 to 0 to 1 and orders returned HTTP 200, 502, and 200. The first incident response omitted the MCP invocation. The repeated question and recovery both produced verified MCP results.

### Phase 03

- Added a shared Python chat interface and CLI with mock as the default and explicit Ollama and Bedrock providers.
- Added provider socket timeouts and per-request output token limits, with usage and latency reporting.
- Verified Ollama locally and Bedrock Nova Micro with the SSO role. Recorded the reported Haiku 5.5 account access block despite an `AVAILABLE` agreement.
- Verified the simulated Bedrock tests, CLI selection and limit wiring, and `make check` offline.

### Phase 02

- Added the orders and inventory FastAPI demo, container images, and Kubernetes manifests for `xentinelops-demo`.
- Added OpenTelemetry tracing to Jaeger, Prometheus HTTP metrics, and JSON request logs with trace correlation.
- Added a provisioned Grafana dashboard for request rate, HTTP 5xx percentage, and p95 request latency by service.
- Added the `InventoryHighErrorRate` Prometheus rule and a local Alertmanager receiver.
- Verified and documented the reversible inventory HTTP 500, one-second delay, and scale-to-zero incidents, including alert delivery, recovery, and observed resource use.

### Phase 01

- Successfully recreated the local kind cluster with Cilium and verified CoreDNS readiness and Service DNS.
- Added smoke manifests for the namespace, LimitRange, Nginx and its Service, and BusyBox. The separate ingress policy blocked HTTP until it was removed.
- Recorded 79 passing Cilium tests and 307 actions, with 59 tests and 1 scenario skipped. Verified forwarded and dropped traffic manually through Hubble Relay. The suite disabled automated flow validation.

### Phase 00

- Added a local Python bootstrap and Make targets for setup and read-only checks.
- Documented the development tool inventory and verified Ollama inference on CPU with `qwen2.5:1.5b`.
- Recorded Docker, Compose, and Git validation results and permission blockers.
- Added project status tracking and Git ignore rules for local tools, environments, credentials, and Terraform state.
