# Phase 06 Alertmanager incident ingestion

`POST /webhooks/alertmanager` validates the batch before processing it. Each alert uses its own status. A firing alert returns an incident ID. A resolved alert returns a null incident ID and leaves existing incidents as they are. The endpoint accepts the standard webhook envelope and uses the fields needed by this workflow. [Alertmanager webhook configuration](https://prometheus.io/docs/alerting/latest/configuration/#webhook_config)

SQLite uses a composite primary key on the fingerprint and start time. Start times are normalized to UTC with nanosecond precision. The webhook commits the incident ID and report before starting the same workflow as `POST /incidents`. On retry, a reservation without a checkpoint starts the workflow under the reserved ID. A pending checkpoint resumes under that ID. A finished incident is reused. Run the local API with a single worker as in Phase 05.

## Run locally

Start the API from the repository root using an isolated database.

```bash
test_dir=$(mktemp -d)
XENTINELOPS_EVIDENCE_MODE=simulated \
XENTINELOPS_CHECKPOINT_DB="$test_dir/incidents.sqlite3" \
  .venv/bin/python -m uvicorn xentinelops_incidents:app --host 127.0.0.1 --port 18086
```

In another terminal, send the InventoryHighErrorRate fixture twice.

```bash
fixture=tests/fixtures/alertmanager-inventory-firing.json
url=http://127.0.0.1:18086/webhooks/alertmanager
for attempt in 1 2; do
  curl -fsS -H 'Content-Type: application/json' --data-binary "@$fixture" "$url" | jq .
done
```

Both responses carry the same incident ID. Use that ID with `GET /incidents/{incident_id}` to inspect the simulated investigation.

```bash
.venv/bin/python -m unittest discover -s tests -p test_alertmanager_ingestion.py -v
make check
```

The tests verified the first delivery, repeated deliveries across an API lifespan restart, equivalent timestamps with different offsets, distinct occurrences with the same fingerprint, and resolved alerts in a mixed batch. Four concurrent deliveries shared a single incident. An injected failure after reservation and before checkpoint creation returned HTTP 500. The retry after reopening SQLite completed the reserved incident under its original ID. A malformed batch returned HTTP 422 before creating any reservation.

## Live Alertmanager delivery in Kind

The Alertmanager route sends only `InventoryHighErrorRate` to `incident-webhook` with resolved notifications enabled. The root receiver remains `local`. Docker reported gateway `172.18.0.1`, which Ubuntu assigned to `br-c30699e11e8a`. The test API listened only on `172.18.0.1:18086` and used a separate SQLite file with simulated evidence.

```bash
docker network inspect kind --format '{{json .IPAM.Config}}'
ip -4 -o addr show
XENTINELOPS_EVIDENCE_MODE=simulated \
XENTINELOPS_CHECKPOINT_DB="$(mktemp -d)/incidents.sqlite3" \
  .venv/bin/python -m uvicorn xentinelops_incidents:app --host 172.18.0.1 --port 18086
```

From another terminal, verify reachability before applying the configuration.

```bash
demo() { kubectl --context kind-xentinelops -n xentinelops-demo "$@"; }
demo exec deploy/alertmanager -- wget -qO- -T 5 http://172.18.0.1:18086/openapi.json |
  jq -e '.paths | has("/webhooks/alertmanager")'
demo apply -f infra/demo/alertmanager.yaml
demo rollout restart deploy/alertmanager
demo rollout status deploy/alertmanager
demo exec deploy/alertmanager -- amtool check-config /etc/alertmanager/alertmanager.yml
demo port-forward --address 127.0.0.1 svc/orders 18190:8000
```

For the test, a temporary copy used a 1-second group wait, a 5-second group interval, and a 15-second repeat interval on the webhook route. Applying the repository manifest again restored the inherited timing. Before enabling the fault, the test confirmed both inventory fault flags were false. Its cleanup handler restored the fault flag on exit, including on validation failures.

```bash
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

Once two firing deliveries have arrived, stop the fault loop. Continue sending regular requests for `demo-500` until the one-minute alert window clears. Verify that orders returns HTTP 200 and the resolved delivery carries a null incident ID.

The firing deliveries at `2026-12-15T23:01:17.640726+00:00` and `2026-12-15T23:01:37.538073+00:00` both returned HTTP 200. They shared fingerprint `6c99cf1b7b3f50cd`, normalized start time `2026-12-15T23:01:12.620000000Z`, and incident ID `c0183307-6b64-4ac0-9ee7-0828b90829c2`. Orders returned HTTP 502 during the fault and HTTP 200 after restoration. The resolved delivery at `2026-12-15T23:03:12.552045+00:00` returned HTTP 200 and a null incident ID. SQLite contained one occurrence and one incident thread, and GET returned the completed simulated investigation. The Prometheus rule was inactive after recovery, the original timing was restored, and the temporary API listener was stopped.

## Slack Socket Mode

Enable Socket Mode in the Slack app, create an app-level token with `connections:write`, register `/xentinelops`, and install the app with the `commands` scope. Supply the app-level token as `SLACK_APP_TOKEN` and the bot token as `SLACK_BOT_TOKEN` through your local environment. [Slack Bolt Socket Mode](https://docs.slack.dev/tools/bolt-python/concepts/socket-mode/) · [Slash command handling](https://docs.slack.dev/tools/bolt-python/concepts/commands/)

Install the dependencies and start the incident API in simulated mode from the repository root.

```bash
.venv/bin/python -m pip install -r requirements-orchestration.txt -r requirements-slack.txt
XENTINELOPS_EVIDENCE_MODE=simulated \
  .venv/bin/python -m uvicorn xentinelops_incidents:app --host 127.0.0.1 --port 18086
```

In a second terminal with both Slack tokens available, point Bolt at the API base URL and start the listener.

```bash
XENTINELOPS_API_URL=http://127.0.0.1:18086 .venv/bin/python -m xentinelops_slack
```

Send `/xentinelops orders devuelve HTTP 502` in Slack. The listener acknowledges the command before calling `POST /incidents`, then privately replies with the incident ID and execution status. A blank report receives usage guidance. An HTTP error, timeout, or invalid API response receives a brief error.

The handler tests simulate Slack and HTTP. They check acknowledgment ordering, report forwarding, the success reply, missing input, HTTP errors, timeouts, and invalid API responses.

```bash
.venv/bin/python -m unittest discover -s tests -p test_slack_ingestion.py -v
```

## Optional Slack notifications for Alertmanager incidents

Set `XENTINELOPS_SLACK_CHANNEL_ID` to the destination channel ID and supply the existing bot's `SLACK_BOT_TOKEN` in the incident API process environment. The bot needs `chat:write` and access to the destination channel. Install `requirements-slack.txt` in the same virtual environment. An unset or empty channel ID disables notifications. The API sends messages through the Slack Web API. Socket Mode serves the separate slash command process. [Slack Web API client](https://docs.slack.dev/tools/python-slack-sdk/web/)

After a firing webhook produces an incident, the API sends the alert name, service, incident ID, workflow status, and simulated-evidence flag. SQLite records the destination and delivery status in `incident_slack_deliveries`. The reservation is committed before the Slack call. A confirmed response stores the Slack message timestamp. Explicit API rejection records `failed` and its error code. A timeout, missing confirmation, or interrupted attempt remains `uncertain`. Existing reservations suppress automatic resends, including after an API restart. The incident remains available through GET when Slack delivery fails.

Run the simulated Slack cases from the repository root.

```bash
.venv/bin/python -m unittest discover -s tests -p test_slack_notifications.py -v
make check
```

The tests confirmed a single publication across two API lifespans, a rejection that preserved the incident, and a timeout recorded as uncertain that suppressed another send. The tests replaced the Slack client before the API started.

### Live Slack notification

On December 15, 2026, the active API received two firing deliveries at 23:56:03 and 23:56:22 UTC. Both returned HTTP 200 and incident ID `68a71eac-288a-46b1-9f2d-90a7df80c8dc` for fingerprint `6c99cf1b7b3f50cd` and start time `2026-12-15T23:55:57.620000000Z`. A temporary local relay captured the webhook responses while forwarding them to the running API. SQLite recorded exactly one confirmed Slack publication with message timestamp `1797378963.043559`. The rollout restored inventory, orders returned HTTP 200 for `demo-500`, and Alertmanager's original configuration was restored.

## Optional GitHub change correlation

Set `XENTINELOPS_ENABLE_GITHUB=true` in the incident API process to enable read-only commit lookup for firing Alertmanager incidents. The request is limited to `bguevara2010/XentinelOps` on `main`. Set `XENTINELOPS_GITHUB_WINDOW_HOURS` to change the default 24-hour window, or `XENTINELOPS_GITHUB_TIMEOUT` to change the default five-second socket timeout. The normalized alert `startsAt` is the end of the window. Dates are compared in UTC and use the Git committer date. [GitHub List commits API](https://docs.github.com/en/rest/commits/commits#list-commits)

The incident's `github_correlation` field records the window, lookup status, and up to five matching changes with their SHA, first-line title, date, and URL. A completed lookup is reused on duplicate webhook deliveries. An empty result is saved as `no_changes`. A request or response failure is saved as `error`, and incident processing continues. The changes provide temporal correlation only. The incident keeps its original diagnosis.

```bash
.venv/bin/python -m unittest discover -s tests -p test_github_correlation.py -v
make check
```

The simulated GitHub responses covered commits inside and outside the window, the five-result cap, an empty response, and HTTP 503. Every case preserved the completed simulated diagnosis and returned the saved correlation after reopening the same SQLite file.

### Live GitHub correlation

The saved SQLite checkpoint for incident `5b5e083d-582a-4f89-96ce-c2255adc8d7d` recorded a successful lookup on `bguevara2010/XentinelOps` at `main`. The 24-hour window ran from December 14, 2026 at 22:10:00 UTC to December 15, 2026 at 22:10:00 UTC, the alert's start time.

| Commit (SHA) | Committer time (UTC) | Title |
| --- | --- | --- |
| [`a9ef4aacb5c5863f127e54da64fbfb20e65436ef`](https://github.com/bguevara2010/XentinelOps/commit/a9ef4aacb5c5863f127e54da64fbfb20e65436ef) | 2026-12-15 22:07:27 | Merge pull request #6 from bguevara2010/phase-05/langgraph-orchestration |
| [`c1e308fb31a5560f0f241f9545bcaae77c56d2b1`](https://github.com/bguevara2010/XentinelOps/commit/c1e308fb31a5560f0f241f9545bcaae77c56d2b1) | 2026-12-15 22:05:09 | Add checkpointed incident orchestration with LangGraph |

The two commits provide temporal context for the saved investigation. The existing diagnosis remained intact. All 34 tests, `make check`, and `git diff --check` passed at closeout.
