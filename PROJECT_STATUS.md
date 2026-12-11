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
