# XentinelOps

An operations lab for investigating Kubernetes incidents and reviewing
infrastructure changes. An HTTP 502 can point at a dependency, a rollout,
or another failure that an alert alone cannot distinguish. XentinelOps
combines incident orchestration with verified evidence, then lets an
operator decide whether a proposed change should reach GitHub and the
cluster.

- **Investigate.** Alertmanager opens a deduplicated incident. LangGraph
  checks deployment health through a read-only kagent tool and can fall
  back to direct MCP. The console presents evidence, findings, and
  historical references. An approved RCA can be indexed and retrieved
  during a later incident.
- **Change infrastructure.** Request a narrowly scoped replica change,
  inspect the generated Git diff, get independent approval, and publish a
  draft PR. Argo CD synchronizes a reviewed merge manually. A revert PR
  restores the prior desired state.
- **Measure and constrain inference.** SQLite records usage and reserves
  an output-token budget per incident. Prometheus, Grafana, and Jaeger show
  model activity, budget blocks, estimated Bedrock spend, and investigation
  traces.

## Run local verification

Use Ubuntu with Bash, Git, Make, Python 3.12 with venv support, Docker with
Compose, and curl. The suite uses a local OPA container and simulated
external dependencies. Kind and provider accounts are unnecessary for
these checks.

```bash
make bootstrap
.venv/bin/python -m pip install -r requirements-orchestration.txt -r requirements-rag.txt -r requirements-slack.txt -r requirements-bedrock.txt
docker compose -f infra/opa/compose.yaml up -d
curl -fsS --retry 15 --retry-connrefused --retry-delay 1 http://127.0.0.1:18181/health
make check
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python -m scripts.evaluate_incidents
```

**Verified locally:** all eight evaluator cases, all 61 tests, and
`make check` passed. The evaluator uses a fresh SQLite database per case
and fails the command if any expectation differs.

## Explore the lab

- [Demo guide](docs/demo.md) walks through alert intake, Slack, investigation,
  RCA approval and retrieval, and a GitOps rollout and revert. It identifies
  the external write points and provides a rehearsal path with simulated
  dependencies.
- [Interview script](docs/demo-script.md) gives the screen order, talking
  points, and evidence for the portfolio walkthrough.
- [Incident investigation diagram](docs/architecture.md#incident-investigation)
  traces the alert through LangGraph, kagent, MCP, and fallback.
- [Controlled GitOps diagram](docs/architecture.md#controlled-gitops)
  traces the change through approval, publication, sync, and revert.
- [Design decisions, threat model, and deployment](docs/architecture.md)
  explain the controls demonstrated in the lab, their limitations, and
  the manual setup.
- [Project status](PROJECT_STATUS.md) and [changelog](CHANGELOG.md) record
  results and changes by phase.

[GitHub Actions verification](.github/workflows/verify.yml) defines the
same checks for pull requests and pushes to `main`. Live deployment,
workflow credentials, publication, and Argo CD sync remain operator steps.
