# Phase 10 · Model usage and reliability

The incident API records direct model calls for the deployment-health
fallback summary and the investigation chat in `incident_model_calls` in
the existing SQLite database. Each row records a call ID, incident ID,
operation, provider, model, start time, input and output tokens, latency in
milliseconds, and outcome. The ledger keeps no prompts, model replies, or
provider credentials. A mock provider call is explicitly marked simulated
in the API and console.

`GET /incidents/{incident_id}` and the authenticated console detail return
`model_usage`. The console also refreshes the usage section after asking a
question. The total sums the non-null input and output counts of real
providers. A measured zero counts as zero. A direction without any
measurements and a total without any measured tokens are returned as
`null`. The call list retains each unknown field as `null`, and
`incomplete_usage_call_ids` identifies calls missing either token count.
A partial total is the sum of the reported counts. Mock tokens do not
contribute to measured totals.

The fallback inserts its existing per-incident reservation and the new
usage row in one transaction before invoking the provider. Resuming an
incident respects the original reservation, even when the result never
reached the LangGraph checkpoint. If the provider result reached SQLite,
its metrics remain available when the graph result was lost. An
interruption before the ledger records the outcome leaves a `pending` row
with unknown metrics. An observed provider failure records `failed` and
client elapsed time with unknown token counts. A successful response uses
the measured client latency reported in `ChatResult` when available.

The initial scope is the Bedrock fallback summary, Ollama console chat,
and their mock modes. Calls internal to kagent, embedding searches, and the
graph's simulated diagnosis are outside this ledger. Historical calls
predating the ledger are not inferred or backfilled. Opening or reopening
an incident reads SQLite and performs no inference. Questions with no
matching source and denied chat requests do not call a model.

## Reproduce the offline checks

Start local OPA as described in [Phase 08](phase-08.md), then run:

```bash
.venv/bin/python -m unittest discover -s tests -p test_incident_fallback.py -v
.venv/bin/python -m unittest discover -s tests -p test_incident_model_usage.py -v
.venv/bin/python -m unittest discover -s tests -p test_incident_chat.py -v
make check
```

The Bedrock fixture returned 12 input and 6 output tokens. The stored
total was 18, and resuming after interruption preserved one model-call
row and did not invoke the provider again. An earlier interruption
preserved a single pending row with `null` usage. The Ollama fixture
reported 12 input and 3 output tokens at 41.5 ms, a partial measurement
with zero input tokens, and one failed call. The measured total remained
15 and the last two calls were identified as incomplete. Both incident
detail endpoints returned the same rows and totals after restarting the
API, with the provider call count unchanged. The console chat's mock-only
test identified its call as simulated with a `null` measured total.

## Per-incident output token budget

Set `XENTINELOPS_INCIDENT_OUTPUT_TOKEN_BUDGET` to a non-negative integer
before starting the incident API. The default is **256 output tokens**.
Zero disables real Ollama chat and Bedrock summaries. An incident keeps its
configured limit from the first admitted real call, including across
restarts. Mock calls remain simulated and use no budget.

Ollama chat reserves its full 16-token response cap. Bedrock reserves
`XENTINELOPS_FALLBACK_MAX_OUTPUT_TOKENS` (64 by default). Both use the same
balance. SQLite serializes the available-balance check and reservation in
one write transaction, before provider I/O. For Bedrock that transaction
also claims the existing single-attempt slot. A blocked request returns
`budget_exhausted` and explains the requested maximum and available
balance. The console displays this reason. A blocked summary keeps the
verified evidence and deterministic diagnosis.

The incident detail shows `model_usage.output_budget` with `limit`,
`confirmed`, `reserved`, and `remaining`. The confirmed total includes
known output counts already in the incident ledger. A provider-reported
count replaces the corresponding full reservation with the actual
charge, including when the provider reports zero. When the output count
is unavailable, the reservation remains held across retries and restarts.
Existing ledger rows without a historical reservation contribute known
output counts only.

```bash
.venv/bin/python -m unittest discover -s tests -p test_incident_output_budget.py -v
.venv/bin/python -m unittest discover -s tests -p test_incident_fallback.py -v
make check
```

With simulated providers, a 16-token Ollama reservation settled at three
confirmed tokens and left 13 available. The next 16-token request was
blocked. Two overlapping requests against a 16-token budget produced
one reservation and one rejection before provider invocation. A pending
16-token reservation continued to block a new request after restarting
the API. A Bedrock summary requiring 19 tokens was blocked at an
18-token limit with no provider call and no loss of evidence or diagnosis.
In a separate shared-budget case, Bedrock settled at six output tokens
and left 15 of 21 tokens, so the same incident's Ollama request was
blocked before inference.

## Versioned incident evaluation

Run the version 1 case set from the repository root.

```bash
.venv/bin/python -m scripts.evaluate_incidents
```

The command loads
[the eight versioned cases](../tests/fixtures/incident-evaluation-v1.json).
It starts FastAPI through its in-process HTTP test client, with a fresh
temporary SQLite database for each case. The evaluator shares the A2A,
MCP, and provider fixtures with the existing regression tests. The local
OPA service, Kind, Ollama, and AWS are unnecessary for this command.

Each result reports incident state, finding and diagnosis source, evidence
source and verification, fallback state and error, recorded usage, and
counted model and MCP calls. Each case also checks that GET returns the
same incident as POST.
Failures include expected and observed values by field. The JSON ends
with a per-run pass/fail count and any failed case makes the command exit
with code 1. Use `--cases /path/to/cases.json` to evaluate another version 1
case file. The API latency is measured against local simulated
dependencies. Provider latency and tokens are fixture values where
available, and the measurements are flagged as simulated dependencies.

| Case | Observed result | Provider calls |
| --- | --- | --- |
| Healthy inventory | Completed, availability met, verified A2A evidence | None |
| Unavailable inventory | Completed, zero available, verified A2A evidence | None |
| A2A text only | Investigation incomplete, unverified evidence, no diagnosis | None |
| Simulated incident | Completed with a mock diagnosis and simulated evidence | One mock call |
| A2A timeout with fallback | Completed with verified direct MCP evidence and zero available | One simulated Bedrock call, 12 input tokens, 6 output tokens, 41.5 ms |
| Fallback budget exhausted | Completed with the same verified diagnosis and a blocked summary | None |
| A2A and direct MCP timeout | Investigation incomplete, no verified evidence from MCP, no diagnosis, `mcp_timeout` | None |
| Direct MCP succeeds and the summary provider fails | Completed with the verified zero-available finding, `summary_provider_error`, and unknown tokens | One failed simulated Bedrock call |

All eight cases passed. The budget-blocked case was already present. The
MCP-timeout and summary-provider-error cases complete the failure matrix.
The evaluator checks that unknown input and output counts are `null` in
the API and that the provider error leaves its 19-token reservation
held. A separate earlier run with an intentionally wrong expected finding
exited with code 1 and reported both the incorrect expectation and the
observed finding.

### Console verification of the failure matrix

Chrome opened each incident through the authenticated console backed by
the same simulated dependencies and temporary SQLite database.

| Scenario | Console observation |
| --- | --- |
| A2A and MCP time out | The investigation is incomplete. The console shows no diagnosis and explains that direct MCP supplied no verified evidence and the model was skipped. The usage list is empty. |
| The summary provider fails after valid MCP evidence | The investigation remains completed. The verified zero-available diagnosis stays visible. The console shows a summary-unavailable notice, a failed model call with input and output unavailable, and 19 reserved output tokens. |
| Budget blocks the summary | The verified diagnosis stays visible. The console says the model requires 19 output tokens and only 18 are available. The usage list is empty. |

All three showed “Measured tokens unavailable.” This indicates missing
measurements. It does not replace the separate confirmed and reserved
budget values.

## Live spot checks

Before the model tests, Kubernetes reported one desired, one ready, and
one available replica for `xentinelops-demo/inventory` in
`kind-xentinelops`. The console used a temporary SQLite copy of incident
`a19d036f-cd6d-4f86-8cb0-8d23cad1fc25`, which already contained verified
`direct_mcp` evidence for those same counts.

The console question “How many inventory replicas are available?” returned
the saved evidence excerpt with one desired, one ready, and one available.
The live `incident_chat` call used Ollama and `qwen2.5:1.5b`. The API
recorded 66 input tokens, 2 output tokens, and 12,350.260 ms of client
latency. The incident had 254 of 256 output tokens remaining, with 2
confirmed and 0 reserved. GET returned the recorded metrics.

These are one-off client measurements. Console chat selects an excerpt
from saved evidence. A Bedrock fallback summary is a different operation
with a different prompt and request path. Report unavailable token
counts as `null`.

### Live fallback summary

After authorization, one POST created incident
`5cdc9c7f-e5b8-40df-961b-4567c4321240`. The configured A2A URL used a
loopback port with no listener and recorded `a2a_connection_error`.
The direct MCP client was available through a local Kubernetes
port-forward and returned one desired, one ready, and one available
inventory replica, matching the Kubernetes snapshot. LangGraph stored
the deterministic finding `desired_availability_met` and kept the cause
`unverified`.

The separate fallback summary ran once with the `xentinelops-personal`
profile in `us-east-1` on `amazon.nova-micro-v1:0`. SQLite recorded
**117 input tokens, 64 output tokens, and 2,592.493 ms** of Python client
latency. The 64 output tokens were confirmed, the reservation was released,
and 192 of 256 output tokens remained. The model text ended mid-sentence
at the 64-token cap and speculated about what MCP might refer to. The saved
diagnosis used only the verified replica counts.

A subsequent GET returned the same result and model usage as POST. The
temporary database contained exactly one fallback attempt and one Bedrock
model-call row for that incident. Both spot checks reported input and
output tokens. The API represents unreported counts as `null`.

## Prometheus and OpenTelemetry

The API exposes `/metrics` with model attempts, outcomes, separate
input and output token counters, a client latency histogram, and budget
blocks. Metrics group by operation, provider, and result as applicable.
The unknown-usage counter also uses an input or output direction. A
missing token count increments that counter and creates no sample in
the corresponding token counter. An actual reported zero is a known
measurement. Budget blocks have their own counter and produce no
inference attempt, inference result, or provider latency.

The API creates explicit spans under the incident investigation, resume,
or chat operation. The investigation ID is an attribute on the root span
and is excluded from metric labels. A2A, direct MCP, and inference each
have their own spans. A budget-blocked path has a budget-block span.
The instrumentation excludes prompts, complete responses, credentials,
and automatic exception messages from exported spans. Set
`XENTINELOPS_OTLP_TRACES_ENDPOINT` to export by OTLP/HTTP. Metrics work
without a trace exporter. [OpenTelemetry Python exporters](https://opentelemetry.io/docs/languages/python/exporters/)

### Local lab wiring

Install the orchestration requirements. In the current Kind lab the host
bridge is `172.18.0.1`. Confirm the IPv4 gateway with
`docker network inspect kind` and update the static target in
`infra/demo/prometheus.yaml` if the gateway has changed. For this lab,
start the incident API on that bridge address and port 18087 with a
temporary database and simulated dependencies. Keep the normal API
loopback binding when Prometheus is not scraping from Kind.

```bash
.venv/bin/python -m pip install -r requirements-orchestration.txt
k() { .tools/bin/kubectl --context kind-xentinelops -n xentinelops-demo "$@"; }
k apply -f infra/demo/prometheus.yaml
# After the updated ConfigMap is visible in the pod:
k exec deployment/prometheus -- promtool check config /etc/prometheus/prometheus.yml
k exec deployment/prometheus -- kill -HUP 1
```

Run these port-forwards in separate terminals.

```bash
k port-forward --address 127.0.0.1 svc/grafana 13003:3000
k port-forward --address 127.0.0.1 svc/jaeger 14318:4318 16687:16686
```

The live simulation used `XENTINELOPS_OTLP_TRACES_ENDPOINT=http://127.0.0.1:14318/v1/traces`.
Prometheus scraped `http://172.18.0.1:18087/metrics` successfully. It
reloaded the existing config without restarting the pod or deleting its
TSDB. The temporary API listener and port-forwards were stopped after
collecting evidence. The scrape target is available when the API is
listening on the configured bridge port.

### Grafana queries and observations

Use the provisioned Prometheus data source in Grafana. These instant
queries show the cumulative observations from the fixture process.
For a running service, use `rate` or `increase` over an appropriate time
window to inspect counter changes.

```promql
sum by (operation, provider) (xentinelops_inference_attempts_total{job="xentinelops-incidents"})
sum by (operation, provider, result) (xentinelops_inference_results_total{job="xentinelops-incidents"})
sum by (operation, provider, result) (xentinelops_inference_input_tokens_total{job="xentinelops-incidents"})
sum by (operation, provider, result) (xentinelops_inference_output_tokens_total{job="xentinelops-incidents"})
sum by (operation, provider, result, direction) (xentinelops_inference_unknown_usage_total{job="xentinelops-incidents"})
sum by (operation, provider) (xentinelops_inference_budget_blocks_total{job="xentinelops-incidents"})
sum by (operation, provider, result) (xentinelops_inference_provider_duration_seconds_sum{job="xentinelops-incidents"})
/
sum by (operation, provider, result) (xentinelops_inference_provider_duration_seconds_count{job="xentinelops-incidents"})
```

Queries executed through the Grafana data source returned two Bedrock
attempts, one successful result, one failed result, and one budget
block. The success was attributed 12 input tokens, 6 output tokens, and
41.5 ms of fixture latency. The failure incremented the unknown-input
and unknown-output counters once each and produced no token samples.
The third request changed only the budget-block counter among the
inference counters. These calls used a simulated provider.

### Jaeger evidence

Trace `ba8d1208174b4e2b00489f97c46cc29d` follows incident
`5162d6fb-5007-4bb3-b0c9-74c7b7c29e21`. Its root
`incident.investigation` span has three children. The `evidence.a2a` span
records `a2a_timeout` and unverified evidence. The `evidence.mcp` span
records verified evidence. The `model.inference` span records a successful
`fallback_summary` with 12 input and 6 output tokens. Open
`http://127.0.0.1:16687/trace/ba8d1208174b4e2b00489f97c46cc29d` while
the Jaeger port-forward is active and the trace is still retained.

```bash
.venv/bin/python -m scripts.evaluate_incidents
.venv/bin/python -m unittest discover -s tests -v
make check
```

The focused telemetry test also uses a local in-memory span exporter to
check parentage and ensure report text, provider exception messages, and
model replies are absent from the exported telemetry.

## A2A circuit breaker

In A2A evidence mode, each API process owns one breaker for its configured
A2A endpoint. It starts closed and opens after
`XENTINELOPS_A2A_FAILURE_THRESHOLD` consecutive connection errors or
timeouts (default **3**). Other A2A responses interrupt that streak and
continue through normal evidence validation. The breaker uses a
monotonic clock and waits `XENTINELOPS_A2A_CIRCUIT_COOLDOWN` seconds
(default **30**) before allowing a probe. Both settings must be positive.
This cooldown is separate from the A2A request timeout.

An open circuit records unverified evidence with reason
`a2a_circuit_open`. After the cooldown, the first incoming request becomes
the single half-open probe. Concurrent requests skip A2A while that probe
is running. A probe with verified evidence closes the circuit and resets
the failure streak. A failed or unverified probe opens the circuit for
another full cooldown.

When `XENTINELOPS_ENABLE_FALLBACK=true`, a skipped request can collect
verified evidence from direct MCP. The incident's output-token budget and
the durable single Bedrock attempt still apply. With fallback disabled,
the incident ends as `investigation_incomplete` without a diagnosis or
model call. Each Uvicorn worker maintains its own breaker. Restarting the
worker resets its breaker state and process-local counters. SQLite
retains incident evidence, token reservations, and model attempts.

The `/metrics` endpoint exposes two bounded counters.

```promql
sum by (from_state, to_state) (xentinelops_a2a_circuit_transitions_total)
sum by (state) (xentinelops_a2a_circuit_skipped_total)
```

The controlled-clock tests opened the breaker after a connection error
and a timeout. They verified skips during the cooldown, reopening after
a failed probe, and normal traffic after a verified probe. Two concurrent
requests were skipped while one half-open probe was in flight. The API
tests verified the direct MCP path with fallback enabled and the
incomplete result with fallback disabled. They also checked the
transition and skip metrics and confirmed that resuming a completed
incident did not add another model attempt.

```bash
.venv/bin/python -m unittest discover -s tests -p test_incident_a2a_breaker.py -v
.venv/bin/python -m scripts.evaluate_incidents
.venv/bin/python -m unittest discover -s tests -v
make check
```

## Estimated inference cost

Incident detail calculates **Estimated inference cost (USD)** from the
SQLite model-call rows. A versioned [tariff catalog](../infra/inference-prices.json)
matches provider, exact model ID, and region. An optional
`XENTINELOPS_PRICING_FILE` overrides the catalog at API startup. Multiple
effective dates can be listed for the same provider, model, and region.
When a Bedrock call is reserved, the API selects the latest tariff
effective on that UTC date and stores its rates, source, effective date,
and region with the call. Configure `XENTINELOPS_BEDROCK_REGION` explicitly
for this match. An unspecified region or a different model ID leaves the
cost incomplete. A restart or a change to the tariff file does not reprice
a stored call.

The estimate multiplies input and output tokens separately by their
corresponding decimal USD rates per million tokens. API responses use
decimal strings to preserve sub-cent precision. If a token count or a
rate is missing, the affected direction and the incident total are
`null`, and the estimate is incomplete. A known zero token count is
priced as zero. Ollama is local inference and its API cost is not
applicable. Mock calls likewise have no API cost. Estimates cover only
the recorded, directly invoked model operations and the stated tariff.

The detail endpoint opens a read-only SQLite connection to the ledger and
calculates from the saved tokens and tariff snapshots. Reading the cost
neither calls an inference provider nor fetches rates. The tests used a
fixture at $1.20 per million input tokens and $4.50 per million output
tokens. Twelve input and six output tokens produced $0.0000144 and
$0.000027, respectively, for a total of $0.0000414. Removing the catalog
during GET and restarting with an empty catalog left the estimate
unchanged. Tests also verified missing tokens, a missing regional rate,
and Ollama's local status.

### Saved Nova Micro example

The saved call on incident `5cdc9c7f-e5b8-40df-961b-4567c4321240`
reported **117 input tokens and 64 output tokens** for
`amazon.nova-micro-v1:0` in `us-east-1`. The AWS regional price list
lists on-demand input at $0.035 and output at $0.14 per million tokens,
effective 2026-12-01. The catalog pins the publication version. The
input SKU is `XAR69MSGZSU6FEM9` and the output SKU is
`YUSGHKDUPQRC75RK`.
[Amazon Bedrock regional price list](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonBedrock/20261211204013/us-east-1/index.json)

| Direction | Calculation | Estimated USD |
| --- | --- | --- |
| Input | 117 × 0.035 / 1,000,000 | 0.000004095 |
| Output | 64 × 0.14 / 1,000,000 | 0.00000896 |
| Total | Input plus output | 0.000013055 |

The original SQLite model row predates tariff snapshots and returns an
incomplete estimate. For this example, the known region from the live
run and the pinned tariff were attached to that call ID in a temporary
copy. Chrome showed the total and effective date, and the prior Ollama
incident showed that API cost was not applicable. Incident detail queries
recorded zero new inference attempts.

```bash
.venv/bin/python -m unittest discover -s tests -p test_incident_inference_cost.py -v
.venv/bin/python -m scripts.evaluate_incidents
.venv/bin/python -m unittest discover -s tests -v
make check
```

## Phase closeout and Grafana cost cards

The versioned [Grafana provisioning manifest](../infra/demo/grafana.yaml)
contains **XentinelOps LLMOps** (`xentinelops-llmops`) and mounts its
dashboard JSON with the existing HTTP Services dashboard. The four top
cards query the active incident API through the provisioned Prometheus
data source. To open the dashboard from Ubuntu:

```bash
k() { .tools/bin/kubectl --context kind-xentinelops -n xentinelops-demo "$@"; }
k port-forward --address 127.0.0.1 svc/grafana 13003:3000
```

Open `http://127.0.0.1:13003/d/xentinelops-llmops/xentinelops-llmops`.
The API exports `xentinelops_estimated_inference_spend_usd` by input or
output direction and `xentinelops_inference_spend_incomplete_calls`.
Each scrape reads persisted Bedrock call and tariff rows from the active
SQLite database. The spend cards show the cumulative estimated Bedrock
cost for that database at scrape time, independent of the dashboard time
window. The fourth card counts Bedrock calls whose estimate is incomplete.
The cost meters describe the known priced usage. The application's
separate enforcement budget applies to **output tokens per incident**.

For the closing browser check, the API used
`XENTINELOPS_CHECKPOINT_DB=/tmp/xentinelops-phase10-cost-YZmNd3/record-copy.sqlite3`.
This was the temporary copy of the saved live-test database with the
documented `us-east-1` region and tariff snapshot associated with the
historical Nova Micro call. The source database was kept as it was. The
117 input tokens at USD 0.035 per million contributed USD 0.000004095.
The 64 output tokens at USD 0.14 per million contributed USD 0.000008960.
Their sum was **USD 0.000013055**.
[Effective AWS price list](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonBedrock/20261211204013/us-east-1/index.json)

The dashboard loaded the four versioned panels and Chrome displayed
`$0.000013055`, `$0.000004095`, `$0.000008960`, and `0` incomplete calls.
The API's inference attempt metric had no samples before or after the
verification. The example SQLite databases and runtime credentials are
outside the staged phase files.

The final code and dashboard passed all eight evaluator cases, the
61-test suite, and `make check`.
