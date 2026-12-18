# XentinelOps architecture

The incident API, console, and SQLite checkpoints run on the lab host.
Kind hosts the instrumented orders and inventory services, Alertmanager,
the kagent investigator, and its deployment-health MCP server. Local
OPA protects console actions. PostgreSQL with pgvector stores runbooks and
approved RCAs separately from incident checkpoints.

## Incident investigation

```mermaid
flowchart LR
    prom["Prometheus alert rule"] --> am["Alertmanager"]
    am --> api["FastAPI webhook and deduplication"]
    api --> graph["LangGraph triage and SQLite checkpoint"]
    api --> slack["Optional Slack delivery"]
    graph --> a2a["A2A client with circuit breaker"]
    a2a --> agent["kagent investigator"]
    agent --> mcp["Read-only deployment health MCP"]
    mcp --> kube["Kubernetes inventory and orders"]
    a2a -->|Transport failure or open circuit| direct["Optional LangGraph direct MCP fallback"]
    direct -->|Lab port-forward or TLS gateway| mcp
    a2a -->|Correlated tool result| verify["Validate evidence"]
    direct -->|Structured replica counts| verify
    verify -->|Verified counts| diagnosis["Deterministic finding"]
    verify -->|Evidence unavailable| incomplete["Investigation incomplete"]
    verify -->|Verified fallback and available budget| model["Optional Bedrock summary"]
    diagnosis --> console["Incident console"]
    model -->|Separate summary| console
    graph --> rag["Optional runbook and RCA retrieval"]
    rag -->|Historical context| console
```

The graph also supports a simulated path for local verification.
Lab port-forwards and the optional gateway are described in
[Phase 08](phase-08.md).

## Controlled GitOps

```mermaid
flowchart LR
    request["Reviewer requests two inventory replicas"] --> preview["Fixed manifest and replica-only diff"]
    preview --> store["SQLite proposal with base SHA and diff hash"]
    store --> review["Independent reviewer"]
    review --> policy{"OPA and server revalidation"}
    policy -->|Denied or stale| stop["Reject or regenerate"]
    policy -->|Approved exact diff| approval["Persist approval"]
    approval -->|Explicit publish by approver| draft["GitHub draft PR"]
    draft -->|Operator reviews and merges| main["GitHub main"]
    main -->|Review live diff and sync manually| argo["Argo CD inventory Application"]
    argo --> two["Inventory at two replicas"]
    two -->|Operator opens and merges revert PR| revert["Revert revision on main"]
    revert -->|Review and sync manually| one["Inventory back to one replica"]
```

The rollout and revert evidence is recorded in [Phase 09](phase-09.md).

## Design decisions and implications

| Decision | Implication |
| --- | --- |
| Verify evidence before diagnosis | A2A must contain the expected tool call for the expected target and a structured response correlated by invocation ID. Direct MCP must return valid counts for the same target. Text alone yields no verified finding. Verified counts drive a deterministic finding. An exact cause requires separate evidence. Retrieved history and generated summaries remain separate from observations. |
| Bind approval to an exact Git diff | The server selects the manifest and validates the one-to-two replica change. Independent approval records the base SHA and diff SHA-256. Publication reconstructs the patch and checks remote main and any existing draft. A stale base requires a fresh review. This preserves the reviewed intent across retries and leaves cluster sync under operator control. |
| Bound tool and provider authority | The investigator gets one MCP tool. The server validates the namespace and Deployment and can only read the named Deployments. Chat reads the saved record. Budget reservations precede direct provider calls, and the Bedrock fallback gets one attempt per incident. The breaker is process-local and does not coordinate across workers. |
| Persist observed usage | SQLite stores reported counts, reservations, outcomes, and tariff snapshots. Unknown counts remain unknown and uncertain calls keep their reservation. Prometheus uses bounded labels. Trace spans can identify an incident while omitting prompts, credentials, and full model responses. |

## Threat model

This lab assumes trusted operators, a local Kind cluster, and a
controlled host. External alert payloads, chat text, generated replies,
retrieved Markdown, and GitHub responses cross trust boundaries.

| Threat | Demonstrated control | Production work |
| --- | --- | --- |
| Unverified tool output or prompt-driven writes | The evidence parser checks the tool, target, call ID, and counts. Chat only uses saved excerpts. The backend denies and audits write requests. Markdown is rendered as text by default. | Extend validation and adversarial evaluation to every new tool and input source. |
| Unauthorized console or change actions | Server-side credential validation and OPA protect console detail, chat, and approval routes, and fail closed. Independent review and the persisted diff fingerprint constrain publication. | Replace local bearer credentials with managed identity and rotation. Protect and authenticate API ingress, including the lab incident and webhook endpoints. Enforce branch protection and required checks in the deployment repository. |
| Unauthorized access to MCP | Cilium blocks unauthorized pod ingress. The MCP ServiceAccount can only get orders and inventory. The lab gateway verifies issuer, audience, subject, and tool access. | Migrate direct routes to an authenticated gateway and address credential rotation. kagent 0.10.7 uses the direct MCP route and cannot read an outbound projected JWT file for these MCP clients. Verify policies and identity enforcement for all production paths. |
| Repeated sends, inference, or publication | SQLite deduplicates alert occurrences, guards Slack delivery, and reserves one Bedrock attempt. Stable Git references support retry reconciliation. | Establish durable multi-instance coordination, backups, retention and recovery procedures, and production observability and quotas. |

## Deployment and automation

The repository contains Bash and Make bootstrap checks, a versioned API
evaluator, Python regression tests, Dockerfiles for the demo services,
Docker Compose for OPA and pgvector, Kind and Kubernetes manifests,
kagent Helm values, and pinned Argo CD installation and Application
manifests. The bootstrap detects Terraform as an optional local tool.
The repository has no Terraform configuration or Terraform deployment
workflow.

The GitHub Actions workflow runs `make check`, the suite, and the
evaluator on Ubuntu with Python 3.12 and local OPA. Its test doubles
cover external services and it has read-only repository access. It
does not build or publish workload images, deploy infrastructure, or
modify a cluster. The workflow commands were verified locally. A
hosted run requires pushing the branch or opening a PR.

For the lab, an operator creates Kind and installs Cilium, builds and
loads the local workload images, applies the Kubernetes manifests,
starts host services, and configures private credentials outside Git.
Install kagent and the MCP service for live investigations, and load
runbooks and approved RCAs into local pgvector when retrieval is needed.
The [demo guide](demo.md) gives the startup order, required ports,
read-only preflight, verification commands, and cleanup. Publishing
to Slack or GitHub and synchronizing Argo CD require explicit operator
steps.
