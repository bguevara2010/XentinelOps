# XentinelOps demo script

Allow five to seven minutes. Open the screens in this order. Use the
[demo guide](demo.md) to prepare the lab and the local credentials before
recording. This rehearsal uses a temporary SQLite database and local
embeddings. Slack publishing, GitHub writes, cluster sync, and billable
model calls require a separate operator decision.

| Screen | What to say | Evidence |
| --- | --- | --- |
| 1. Terminal and Grafana | “Orders depends on inventory. An HTTP 502 tells us a dependency call failed. We use deployment state and traces to establish what we observed.” | The [read-only preflight](demo.md#prerequisites-and-read-only-preflight) checked Kind, OPA, pgvector, and Argo CD. The [Phase 02 drill](phase-02.md) records the 502 and recovery. |
| 2. Saved alert and Slack record | “Alertmanager delivered the same firing occurrence twice. Both deliveries returned one incident ID, and SQLite recorded one confirmed Slack publication.” | Show the [Phase 06 live notification record](phase-06.md#live-slack-notification). Incident `68a71eac-288a-46b1-9f2d-90a7df80c8dc` had message timestamp `1797378963.043559`. |
| 3. Incident Console, then Retrieved references | “This is a new rehearsal incident. Its evidence is labeled simulated. The chat cites the saved diagnosis. The retrieved RCA is a historical lab example with its own incident ID and recovery action.” | Open the rehearsal incident or recreate it using the command below. Show **Evidence**, **Diagnosis**, and **Retrieved references**. The [saved RCA](rca/13a0366b-ddc4-416c-857b-e9b1876b2dda.md) retains its laboratory and simulated-evidence flags. The [Phase 07 record](phase-07.md#approve-and-index-an-rca) shows how it was approved and indexed. |
| 4. Investigation trace or fallback evidence | “If A2A times out, cannot connect, or the circuit is open, the enabled fallback asks MCP directly. The server validates the target and replica counts before diagnosing. A budgeted Bedrock summary is separate. If MCP fails, we cannot verify a finding from that route, and the model is skipped.” | Show the [Jaeger evidence](phase-10.md#jaeger-evidence) for the A2A timeout, MCP verification, and simulated inference in one trace. The [saved live fallback](phase-10.md#live-fallback-summary) recorded 1 desired, 1 ready, and 1 available, with the cause still unverified. |
| 5. Request infrastructure change | “The request becomes a typed preview. The fixed manifest changes only inventory's replica count. The second reviewer approves this exact diff hash and base SHA. If main advances or the diff differs, the server requires a new review.” | Generate **quiero dos réplicas de inventory** and display the base, validations, and one-line diff. The [independent approval evidence](phase-09.md#independent-approval) shows the 403 for self-approval and the 409 for stale or mismatched review. |
| 6. Saved GitHub PRs and Argo CD History | “The prior approval led to a draft PR. An operator merged and synced the reviewed revision, and inventory reached 2/2. A revert PR restored one replica. Argo CD was synced manually after each merge.” | Open [PR #10](https://github.com/bguevara2010/XentinelOps/pull/10) and [revert PR #11](https://github.com/bguevara2010/XentinelOps/pull/11). In Argo CD, point to `bc6e25b` and `8c3acc4` in the sync history and use the [Phase 09 timeline](phase-09.md#live-request-publication-rollout-and-rollback) for the replica measurements. The current comparison revision may be newer when the manifest is unchanged. |
| 7. Close with production scope | “The lab shows verified evidence, narrow access, and an explicit review before infrastructure changes. Production needs managed identities and rotation, authenticated alert ingress, a durable multi-instance state store, and enforced branch controls and operational recovery.” | Use the [threat model and deployment inventory](architecture.md#threat-model). kagent 0.10.7 still uses direct MCP in this lab, and the A2A breaker is per process. |

## Recreate the rehearsal screen

Use the [shared startup steps](demo.md#start-the-shared-local-services).
Bind the API to loopback on port 18086, leave both arguments to
`start_api` empty, and keep mock evidence and chat enabled. Use the
existing indexed corpus or the [approved RCA example](phase-07.md#reproduce-the-approved-laboratory-example).

```bash
api=http://127.0.0.1:18086
incident_id=$(curl -fsS "$api/incidents" -H 'Content-Type: application/json' \
  -d '{"report":"orders devuelve HTTP 502 al consultar inventory"}' | jq -er .incident_id)
printf '%s\n' "$incident_id"
```

Open `http://127.0.0.1:18086/console` as the viewer using that ID, and
ask **What is the saved diagnosis?**. Use a reviewer session for
**Generate preview**. Leave the proposal pending. Stop the temporary
listeners when finished.

## Rehearsal record

The read-only preflight confirmed a Ready Kind node, the demo services,
healthy pgvector and OPA, and a Synced / Healthy Argo CD Application.
Ollama was initially down, so the rehearsal started a temporary
loopback listener using the existing local embedding model. The index
was queried as it stood.

Chrome opened incident `d2b19463-25dd-4692-b716-9db997719ccc`, displayed
the simulated `orders-upstream` observation, answered from **Saved
diagnosis**, and showed the retrieved RCA for
`13a0366b-ddc4-416c-857b-e9b1876b2dda`. The reviewer created pending
proposal `e03e97f0-8274-47ce-a0bb-e8f0dc000a1d`, which showed
`spec.replicas: 1 → 2` for `xentinelops-demo/inventory`. The cluster
Deployment spec matched its pre-rehearsal snapshot.

The current Argo CD comparison revision was `94d277b`, with prior
syncs of the scale-up and revert visible in History. The Slack message,
RCA approval and indexing, Bedrock fallback, and scale-up and rollback
use prior evidence. This rehearsal generated no new Slack publication,
GitHub write, approved proposal, cluster sync, or billable inference.
