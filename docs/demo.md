# XentinelOps portfolio demo

Run commands from the repository root on Ubuntu. The walkthroughs use
`kind-xentinelops`, namespace `xentinelops-demo`, and a fresh incident
database. Run [Local verification](#local-verification-without-external-writes)
first if you want to rehearse without external accounts. The live Slack
and GitOps steps each have an explicit publication point.

## Prerequisites and read-only preflight

Use Python 3.12, Git, Docker with Compose, Kind, kubectl, curl, jq, and a
browser. The checked-in manifests expect the local orders and inventory
images to be loaded into Kind. For a fresh lab, prepare the cluster and the
demo workloads using [Phase 01](phase-01.md) and
[Phase 02](phase-02.md). Add kube-state-metrics from
`infra/demo/kube-state-metrics.yaml` for the Kubernetes Health dashboard.
The live RCA walkthrough also needs local Ollama with `all-minilm:22m`
and the dedicated pgvector database. For Slack, use a lab channel and
a bot with `chat:write` and channel access. For draft publication, use the
repository-scoped GitHub App installation token described in
[Phase 09](phase-09.md#publish-an-approved-proposal-as-a-draft-pr).
The live GitOps walkthrough also needs Argo CD v3.6.7 and its matching CLI.

Run these checks before changing the lab. An unavailable endpoint is
expected when its local process or port-forward has yet to start.

```bash
k() { .tools/bin/kubectl --context kind-xentinelops "$@"; }
demo() { k -n xentinelops-demo "$@"; }

git status --short --branch
git ls-remote origin refs/heads/main
docker compose version
docker network inspect kind --format '{{json .IPAM.Config}}'
ip -4 -o addr show
k get nodes
demo get deployments,services
k -n argocd get application xentinelops-inventory
docker compose -f infra/opa/compose.yaml ps
docker compose -f infra/rag/compose.yaml ps
curl -fsS http://127.0.0.1:18181/health
curl -fsS http://127.0.0.1:11434/api/tags | jq -r '.models[].name'
ss -ltn '( sport = :11434 or sport = :15432 or sport = :18181 or sport = :18086 or sport = :18190 or sport = :18082 or sport = :13003 )'
```

On hosts where the login shell lacks the Docker group, use
`sg docker -c 'make check'` and run the Docker preflight in a shell
with the group active. Verify that the Kind IPv4 gateway is assigned to
the host. The versioned Alertmanager receiver uses
`http://172.18.0.1:18086/webhooks/alertmanager`. If the bridge differs,
adapt a temporary copy of the receiver configuration and retain the
original configuration for restoration.

## Start the shared local services

```bash
make bootstrap
.venv/bin/python -m pip install -r requirements-orchestration.txt -r requirements-rag.txt -r requirements-slack.txt
docker compose -f infra/opa/compose.yaml up -d
docker compose -f infra/rag/compose.yaml up -d --wait
```

If OPA was already running on an older policy, run
`docker compose -f infra/opa/compose.yaml restart` and wait for
`curl -fsS http://127.0.0.1:18181/health`. Start Ollama in a dedicated
terminal if it is down, then pull the embedding model from another
terminal and load the indexed corpus.

```bash
OLLAMA_MODELS="$PWD/.tools/ollama-models" OLLAMA_HOST=127.0.0.1:11434 \
  .tools/ollama/bin/ollama serve
```

```bash
.tools/ollama/bin/ollama pull all-minilm:22m
.venv/bin/python -m xentinelops_rag load
```

The loader synchronizes the corpus in the local pgvector database at
`127.0.0.1:15432`. Use the same `XENTINELOPS_RAG_DB_PASSWORD` for
Compose, the loader, and the incident API if your volume uses a custom
password. Run the loader from the root containing the corpus you want
indexed. The main walkthrough uses local embeddings, mock chat and
simulated investigation evidence.

In the operator shell, create credentials outside Git. Use the shell's credential variables for the local browser and keep
their values out of screen recordings.

```bash
umask 077
run_dir=$(mktemp -d /tmp/xentinelops-demo-XXXXXX)
viewer_token=$(.venv/bin/python -c 'import secrets; print(secrets.token_urlsafe(32))')
requester_token=$(.venv/bin/python -c 'import secrets; print(secrets.token_urlsafe(32))')
reviewer_token=$(.venv/bin/python -c 'import secrets; print(secrets.token_urlsafe(32))')
VIEWER_TOKEN="$viewer_token" REQUESTER_TOKEN="$requester_token" REVIEWER_TOKEN="$reviewer_token" \
  .venv/bin/python - "$run_dir/identities.json" <<'PY'
from hashlib import sha256
import json
import os
from pathlib import Path
import sys

Path(sys.argv[1]).write_text(json.dumps({
    f"lab-{name.lower()}": {
        "role": "viewer" if name == "VIEWER" else "reviewer",
        "token_sha256": sha256(os.environ[f"{name}_TOKEN"].encode()).hexdigest(),
    } for name in ("VIEWER", "REQUESTER", "REVIEWER")
}))
PY
api_host=172.18.0.1
api="http://$api_host:18086"
start_api() {
  XENTINELOPS_CHECKPOINT_DB="$run_dir/incidents.sqlite3" \
  XENTINELOPS_APPROVAL_CREDENTIALS_FILE="$run_dir/identities.json" \
  XENTINELOPS_EVIDENCE_MODE=simulated XENTINELOPS_ENABLE_FALLBACK=false \
  XENTINELOPS_ENABLE_KNOWLEDGE=true XENTINELOPS_ENABLE_GITHUB=false \
  XENTINELOPS_CONSOLE_CHAT_PROVIDER=mock XENTINELOPS_OTLP_TRACES_ENDPOINT= \
  XENTINELOPS_SLACK_CHANNEL_ID="${1:-}" \
  XENTINELOPS_GITHUB_PUBLISH_TOKEN_FILE="${2:-}" \
    .venv/bin/python -m uvicorn xentinelops_incidents:app --host "$api_host" --port 18086 &
  api_pid=$!
}
start_api
curl -fsS "$api/openapi.json" | jq -e '.paths | has("/webhooks/alertmanager")'
```

If the health request races startup, retry that GET. Open
`http://172.18.0.1:18086/console` on the host. Use a Kind-bridge-only
listener for the Alertmanager test. For the GitOps-only walkthrough, set
`api_host=127.0.0.1` before restarting and use
`http://127.0.0.1:18086/console`. Optional Grafana access is
`http://127.0.0.1:13003/d/xentinelops-llmops/xentinelops-llmops` after
`demo port-forward --address 127.0.0.1 svc/grafana 13003:3000`.

## Walkthrough 1 · Alert to a reusable RCA

### Receive the alert and inspect the incident

With Slack disabled, check the bridge path and the mounted Alertmanager
configuration. If the receiver has not been installed, apply the
versioned manifest and restart Alertmanager as in
[Phase 06](phase-06.md#live-alertmanager-delivery-in-kind).

```bash
demo exec deploy/alertmanager -- wget -qO- -T 5 "$api/openapi.json" |
  jq -e '.paths | has("/webhooks/alertmanager")'
demo exec deploy/alertmanager -- amtool check-config /etc/alertmanager/alertmanager.yml
demo exec deploy/alertmanager -- grep -F "$api/webhooks/alertmanager" /etc/alertmanager/alertmanager.yml
```

In another terminal, run
`demo port-forward --address 127.0.0.1 svc/orders 18190:8000`.
Optionally forward Prometheus with
`demo port-forward --address 127.0.0.1 svc/prometheus 19095:9090`.

**Slack publication point.** When you choose to send to the lab channel,
restart the API with the same SQLite file, an exported `SLACK_BOT_TOKEN`
from your local secret store, and the destination ID. The first firing
webhook that creates an incident will immediately attempt
`chat.postMessage`. Leave the channel argument empty for a local run. The
separate Slack Socket Mode process is unnecessary for webhook notifications.

```bash
kill "$api_pid"
wait "$api_pid" || true
start_api "$lab_slack_channel_id"
```

Set `lab_slack_channel_id` to the approved lab channel ID before this
restart. Confirm both inventory fault flags are initially false. Then run
the Phase 06 controlled-fault loop in a separate shell with the `demo`
helper available. Stop it with Ctrl-C after the webhook and, if enabled,
the Slack message appear. The exit trap restores the failure flag.

```bash
demo get deploy inventory -o json |
  jq -e '[.spec.template.spec.containers[].env[] |
    select(.name == "INVENTORY_FAULT_ENABLED" or .name == "INVENTORY_DELAY_ENABLED")] |
    length == 2 and all(.[]; .value == "false")'
(
  set -e
  restore_inventory() {
    demo set env deploy/inventory INVENTORY_FAULT_ENABLED=false
    demo rollout status deploy/inventory
  }
  trap restore_inventory EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  demo set env deploy/inventory INVENTORY_FAULT_ENABLED=true
  demo rollout status deploy/inventory
  while true; do
    curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:18190/orders/demo-500
    sleep .2
  done
)
```

Expected results are HTTP 502 from orders during the fault,
`InventoryHighErrorRate` firing, one incident ID for the occurrence,
and one Slack notification if enabled. With standard Alertmanager
timings, allow for the rule's hold time and the webhook's group wait.
Use the Slack message's incident ID or retrieve the newest occurrence
from the temporary SQLite database while the fault loop runs.

```bash
incident_id=$(.venv/bin/python - "$run_dir/incidents.sqlite3" <<'PY'
from pathlib import Path
import sqlite3
import sys

with sqlite3.connect(Path(sys.argv[1]).as_uri() + "?mode=ro", uri=True) as db:
    row = db.execute("SELECT incident_id FROM alertmanager_occurrences ORDER BY rowid DESC LIMIT 1").fetchone()
    if row:
        print(row[0])
PY
)
test -n "$incident_id"
curl -fsS "$api/incidents/$incident_id" | jq '{status,affected_service,evidence,diagnosis}'
```

Open the incident as the viewer. Check the report and simulated evidence,
then ask **What is the saved diagnosis?**. The answer cites the saved diagnosis.
After stopping the loop, run the SKU check and observe the alert clear.
The resolved webhook creates no incident.

```bash
curl -fsS -w '\nHTTP %{http_code}\n' http://127.0.0.1:18190/orders/demo-500
curl -fsS http://127.0.0.1:19095/api/v1/rules |
  jq -r '.data.groups[].rules[] | select(.name=="InventoryHighErrorRate") | .state'
```

### Close, approve, and retrieve the RCA

After confirming HTTP 200, close the incident with the observed recovery.
Open it as the reviewer and select **Approve RCA**, or use the same
authenticated endpoint directly. The approval exports a laboratory RCA
and keeps the simulated-evidence marker. Refresh the index after approval.

```bash
jq -n --arg now "$(date -u +%FT%TZ)" '{
  resolved_at:$now, laboratory:true,
  action:"Restored the inventory demo-500 fault flag to false.",
  recovery_verification:"Orders returned HTTP 200 for demo-500 after rollout."
}' | curl -fsS "$api/incidents/$incident_id/close" \
  -H 'Content-Type: application/json' --data-binary @- | jq -r .rca_markdown

curl -fsS -X POST "$api/incidents/$incident_id/rca/approve" \
  -H "Authorization: Bearer $reviewer_token" | jq .rca_approval
.venv/bin/python -m xentinelops_rag load
```

The Markdown is saved at `docs/rca/<incident_id>.md`. When reopening the
incident, the console distinguishes approval from verified RAG
publication. Create a new incident using the saved RCA title and action
to give the retrieval query a specific match.

```bash
rca_title=$(sed -n 's/^# //p' "docs/rca/$incident_id.md" | head -1)
report="orders devuelve HTTP 502 al consultar inventory. $rca_title. Restored the inventory demo-500 fault flag to false."
new_id=$(jq -n --arg report "$report" '{report:$report}' |
  curl -fsS "$api/incidents" -H 'Content-Type: application/json' --data-binary @- |
  jq -er .incident_id)
curl -fsS "$api/incidents/$new_id" | jq -e --arg prior "$incident_id" '
  .knowledge_context.fragments[] |
  select(.source_type=="rca" and .rca.incident_id==$prior) | {path,rca}'
```

The selected fragment should reference the original incident, its action,
and its laboratory and simulation flags. The new diagnosis uses its
own evidence. Retrieval returns three ranked fragments. If the
assertion finds no match, confirm the export and loader succeeded, then
use the RCA title and exact action with `python -m xentinelops_rag search`
in the virtual environment before retrying with a more specific report.

## Walkthrough 2 · Approved inventory change and GitOps rollback

### Start Argo CD and review the baseline

If the Application is absent, install the pinned resources and wait for
the controller and repository server.

```bash
k apply -f infra/argocd/namespace.yaml
k apply --server-side -k infra/argocd/install
k -n argocd rollout status deployment/argocd-server
k -n argocd rollout status deployment/argocd-repo-server
k -n argocd rollout status statefulset/argocd-application-controller
k apply -f infra/argocd/inventory.yaml
```

Start `k -n argocd port-forward --address 127.0.0.1 svc/argocd-server 18082:443`
in a separate terminal. Open `https://127.0.0.1:18082/`. If you need the
initial lab login, see [Phase 09](phase-09.md#open-the-ui-locally).
The app follows `main` in manual sync mode and selects only
`infra/demo/inventory.yaml`. Its managed resources are the Deployment
and Service named `inventory` in `xentinelops-demo`.

Use local `main` as the base for the proposal. Update its ref by
fast-forward before creating the proposal. Run the update from a clean
checkout, and return to your demo branch afterward.

```bash
git fetch origin
git switch main
git merge --ff-only origin/main
git switch -
git show main:infra/demo/inventory.yaml | grep '^  replicas: 1$'
demo get deploy inventory orders
```

### Preview, review, and decide whether to publish

Keep Slack disabled for this walkthrough. Restart the API on loopback
using the same run directory and credentials if it is still bound to
the bridge.

```bash
kill "$api_pid"
wait "$api_pid" || true
api_host=127.0.0.1
api=http://127.0.0.1:18086
start_api
curl -fsS --retry 10 --retry-connrefused --retry-delay 1 "$api/openapi.json" >/dev/null
change_incident=$(curl -fsS "$api/incidents" -H 'Content-Type: application/json' \
  -d '{"report":"orders devuelve HTTP 502"}' | jq -er .incident_id)
printf '%s\n' "$change_incident"
```

Wait for startup before submitting the incident. In the console, open
it using `requester_token`. Under **Request infrastructure change**,
submit **quiero dos réplicas de inventory** and generate the preview.
The diff changes only `spec.replicas` from 1 to 2. Save the proposal ID,
base SHA, and diff hash. In a separate browser session, use
`reviewer_token`, open the same incident and proposal ID, and select
**Approve change**. The server checks the reviewer differs from the
requester and verifies the base SHA and diff hash. An approved proposal
is saved in SQLite without publishing.

**First GitHub write.** Only when you choose to publish, place the
dedicated installation token in a local mode-0600 file, set the shell
variable `publisher_file` to its absolute path, and restart:

```bash
kill "$api_pid"
wait "$api_pid" || true
start_api "" "$publisher_file"
```

Reopen the same proposal as the reviewer who approved it. Clicking
**Publish draft PR** creates GitHub objects and the stable branch
`xentinelops/proposal-<proposal-id>`, then opens a draft targeting
`main`. Confirm the saved number and URL in the console. If a response
was lost, reopen and retry the **same** proposal to reconcile the branch
and draft. If remote `main` has advanced, refresh the base and generate a
new proposal. Stop at the draft for a demo without a rollout.

**Further GitHub writes.** To demonstrate rollout, an authorized
operator marks the draft ready and merges it in GitHub. For the
reversal later, use **Revert** on that merged PR, review the new PR
for a 2-to-1 change, and merge it. These are separate operator actions.

### Sync the reviewed merge and its revert

Use the matching Argo CD CLI. The isolated kubeconfig keeps the
operator's usual context intact.

```bash
k config view --raw --minify --flatten > "$run_dir/argo-kubeconfig"
k --kubeconfig "$run_dir/argo-kubeconfig" config set-context kind-xentinelops --namespace=argocd
a() {
  KUBECONFIG="$run_dir/argo-kubeconfig" argocd "$@" --core \
    --kube-context kind-xentinelops --config "$run_dir/argo-config"
}
merge_sha=$(git ls-remote origin refs/heads/main | cut -f1)
a app get xentinelops-inventory --hard-refresh
a app diff xentinelops-inventory --revision "$merge_sha"
```

Confirm that `merge_sha` is the approved change's merge SHA in GitHub.
Review the diff before syncing. On first adoption, Argo CD can also add
tracking annotations to the two managed resources. Stop for any
additional specification drift. Run the following only after review.

```bash
a app sync xentinelops-inventory --revision "$merge_sha" --timeout 90
a app wait xentinelops-inventory --sync --health --operation --timeout 90
demo get deploy inventory orders
curl -fsS http://127.0.0.1:18190/orders/demo-001
```

Inventory should reach 2/2 and orders should return
`{"sku":"demo-001","available":true}`. After the revert PR merges,
check that the new `main` SHA is the revert merge, preview the 2-to-1
diff, then synchronize that revision explicitly.

```bash
revert_sha=$(git ls-remote origin refs/heads/main | cut -f1)
a app get xentinelops-inventory --hard-refresh
a app diff xentinelops-inventory --revision "$revert_sha"
# After reviewing the revert diff:
a app sync xentinelops-inventory --revision "$revert_sha" --timeout 90
a app wait xentinelops-inventory --sync --health --operation --timeout 90
demo get deploy inventory orders
curl -fsS http://127.0.0.1:18190/orders/demo-001
```

Expect **Synced / Healthy**, inventory at 1/1, and HTTP 200 from orders.
Never resync the earlier scale-up SHA as cleanup. The desired steady
state is the reverted `main`.

## Local verification without external writes

Run from the root with the local OPA policy loaded. The incident
evaluator uses temporary SQLite and simulated dependencies. The targeted
suite exercises the webhook, the mocked Slack send, the RCA lifecycle,
the preview and independent review, and draft publication against
mocked GitHub. These commands do not use live provider credentials.

```bash
.venv/bin/python -m scripts.evaluate_incidents
(
  unset SLACK_BOT_TOKEN SLACK_APP_TOKEN XENTINELOPS_GITHUB_PUBLISH_TOKEN_FILE
  export XENTINELOPS_ENABLE_GITHUB=false XENTINELOPS_ENABLE_FALLBACK=false
  export XENTINELOPS_SLACK_CHANNEL_ID=
  for test in test_alertmanager_ingestion.py test_slack_notifications.py \
    test_incident_closure.py test_rca_authorization.py test_incident_knowledge.py \
    test_infrastructure_proposals.py test_github_publication.py; do
    .venv/bin/python -m unittest discover -s tests -p "$test" -v || exit
  done
)
make check
```

For a local HTTP rehearsal, start the API with `start_api` and empty
publication arguments. Submit the fixture directly to the webhook rather
than enabling the live fault. Repeat it to check deduplication.

```bash
fixture=tests/fixtures/alertmanager-inventory-firing.json
first_id=$(curl -fsS "$api/webhooks/alertmanager" -H 'Content-Type: application/json' \
  --data-binary @"$fixture" | jq -er '.alerts[0].incident_id')
second_id=$(curl -fsS "$api/webhooks/alertmanager" -H 'Content-Type: application/json' \
  --data-binary @"$fixture" | jq -er '.alerts[0].incident_id')
test "$first_id" = "$second_id"
curl -fsS "$api/incidents/$first_id" | jq -e '.status=="completed" and .evidence[0].simulated'
```

You can open that incident in the console and preview and approve a
change locally. Stop before **Publish draft PR**. Use the automated
closure and approval checks or record the local rehearsal honestly as
a simulation with no live fault.

## Cleanup and evidence

- Stop the traffic loop and verify the fault flag is false, the rollout
  is ready, and the alert becomes inactive. Restore the original
  Alertmanager configuration if you used a temporary change. Do this
  before stopping the webhook listener so it can receive the resolved alert.
- Finish any authorized live GitOps run by syncing the merged revert.
  Leave existing cluster workloads and shared volumes in place.
- Stop only the Uvicorn, Ollama, and port-forwards you started. Stop the
  Compose services only if they were started for this run and are no
  longer needed. Keep the pgvector volume. Remove the temporary SQLite
  database, kubeconfig copy, and locally generated credentials when no
  longer needed. Retain the generated RCA privately, or remove only
  that new Markdown file and rerun `python -m xentinelops_rag load` in
  the virtual environment if you want to remove it from the demo index.
- Clear token variables from the operator shell and close the private
  browser sessions.

### Verification record

Phase 11 checked the local preflight, ran the eight-case evaluator,
ran the 61-test suite with external publication settings cleared, and
ran `make check` and `git diff --check`. A separate loopback API with its own temporary SQLite file accepted the
fixture twice and returned the same incident ID,
`3fab606b-0309-473c-bbe1-f93d1b7b5f8a`. GET returned a completed
investigation with simulated evidence. That HTTP rehearsal disabled
Slack, GitHub correlation and publication, model fallback, and knowledge
retrieval. The preflight observed ready demo workloads, a healthy pgvector service, a responding local
OPA, and a Synced/Healthy Argo CD Application. Ollama was stopped
during the read-only preflight.

Prior evidence provides the live examples. [Phase 06](phase-06.md#live-slack-notification)
recorded one confirmed Slack publication for two deliveries of the same
alert. [Phase 07](phase-07.md#reproduce-the-approved-laboratory-example)
recorded the approved RCA and its retrieval by a new incident.
[Phase 08](phase-08.md#local-incident-console) verified console
authorization. [Phase 09](phase-09.md#live-request-publication-rollout-and-rollback)
recorded the draft publication, the rollout to 2/2 after
[PR #10](https://github.com/bguevara2010/XentinelOps/pull/10), and the
revert to 1/1 after [PR #11](https://github.com/bguevara2010/XentinelOps/pull/11).
Phase 11 did not repeat the live fault, Slack send, GitHub publication,
or Argo CD sync.

For the screen order, speaker notes, and the Chrome rehearsal record, see
the [presentation script](demo-script.md).
