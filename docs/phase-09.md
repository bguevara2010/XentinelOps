# Phase 09 · Controlled GitOps preview

The incident console has a separate **Request infrastructure change** panel.
A reviewer can request a preview for two replicas of the inventory Deployment
in `xentinelops-demo`. FastAPI authenticates the bearer credential and asks
OPA to authorize `infra.propose` or `infra.proposal.read` using the verified
identity, role, server-selected action, and incident ID. A reviewer can open a saved proposal by incident ID and proposal ID. The scope and wording are checked by the server.
For example, `quiero dos réplicas de inventory` is supported. A request for
orders or an unspecified replica count returns HTTP 422.

The rule selects `infra/demo/inventory.yaml` and reads it from the commit
resolved from local `refs/heads/main` at proposal time. The preview replaces the committed
replica scalar and checks that reparsing the full YAML stream changes only
`spec.replicas` on the expected Deployment. SQLite stores the proposal ID,
incident ID, requester, typed target, manifest path, base commit SHA, unified
diff, SHA-256 of the diff's UTF-8 bytes, and validation results. Reopening
reads the saved proposal. Preview generation performs no write to Git or
Kubernetes.

## Reproduce in the browser

From the repository root, start OPA and restart it if it was already running
with a previous policy. Create a local reviewer credential file outside Git
and start the incident API in simulated mode using the commands in
[Phase 08](phase-08.md). Keep the same `XENTINELOPS_CHECKPOINT_DB` and
credential file for the restart test.

```bash
docker compose -f infra/opa/compose.yaml up -d
docker compose -f infra/opa/compose.yaml restart
curl -fsS http://127.0.0.1:18181/health
curl -fsS -H 'Content-Type: application/json' \
  -d '{"report":"orders devuelve HTTP 502"}' \
  http://127.0.0.1:18088/incidents | jq -r '.incident_id'
```

1. Open `http://127.0.0.1:18088/console` with the returned incident ID and
   reviewer credential.
2. Enter `quiero dos réplicas de inventory` in **Request infrastructure
   change** and choose **Generate preview**. Copy the proposal ID. Verify
   that the diff replaces `replicas: 1` with `replicas: 2`.
3. Submit `quiero dos réplicas de orders`. The panel reports the scope
   constraint and clears the diff.
4. Restart Uvicorn with the same SQLite and credentials files. Open the
   incident again, enter the saved proposal ID, and choose **Open proposal**.
   The requester, target, base SHA, diff hash, validations, and diff match
   the initial preview.

## Observed results

Chrome returned HTTP 201 for proposal
`32d27d01-67f1-4758-adcf-b12b65a59a0b` on incident
`290c51d5-638c-40ca-bd55-9a7305121ba8`, using base revision
`10549fc265eb008134ee5e6bbcf0928dbdd5cf4a`. The diff hash was
`cb0345b4cc0f442e4323bcdf4264d2f0d482dd4da63ec70b40c5e2c95c6a51d5`.
The orders request returned HTTP 422. After restarting Uvicorn, the console
recovered the identical proposal with HTTP 200. The worktree diff, inventory
manifest bytes, and live Deployment spec in `kind-xentinelops` matched
before and after the browser test. Inventory remained at one desired replica.

The API tests also covered missing credentials, viewer denial, incomplete
requests, access by a different reviewer, and invalid base manifests.

## Independent approval

A second reviewer can open a proposal by ID and see its saved diff and
validations. The console sends the displayed base SHA and diff SHA-256 to
`POST /console/incidents/{incident_id}/infrastructure-proposals/{proposal_id}/approve`.
OPA compares the authenticated reviewer with the requester taken from
SQLite. A reviewer cannot approve their own proposal.

The server checks both review values against the saved proposal, resolves
the current local `main`, and rebuilds the expected diff from the committed
manifest. Approval requires an exact match to the validated change from one
to two replicas on `xentinelops-demo/inventory`. If local `main` has moved,
the API records `stale`, returns HTTP 409, and asks the reviewer to regenerate
the proposal. Refresh local `main` through the normal Git workflow before
using it as the review baseline.

SQLite records the reviewer, UTC timestamp, base SHA, and diff hash. A
repeat approval with matching review values returns the first approval,
including its original timestamp. The approval stage ends with that
persisted record.

### Reproduce the review in the browser

Create two local reviewer credentials. Keep the file outside Git and enter
each token into its own browser session.

```bash
umask 077
lab_dir=$(mktemp -d)
requester_token=$(.venv/bin/python -c 'import secrets; print(secrets.token_urlsafe(32))')
approver_token=$(.venv/bin/python -c 'import secrets; print(secrets.token_urlsafe(32))')
REQUESTER_TOKEN="$requester_token" APPROVER_TOKEN="$approver_token" \
  .venv/bin/python - "$lab_dir/reviewers.json" <<'PY'
from hashlib import sha256
import json
import os
from pathlib import Path
import sys

Path(sys.argv[1]).write_text(json.dumps({
    f"lab-{role.lower()}": {
        "role": "reviewer",
        "token_sha256": sha256(os.environ[f"{role}_TOKEN"].encode()).hexdigest(),
    } for role in ("REQUESTER", "APPROVER")
}))
PY
XENTINELOPS_APPROVAL_CREDENTIALS_FILE="$lab_dir/reviewers.json" \
XENTINELOPS_CHECKPOINT_DB="$lab_dir/incidents.sqlite3" \
XENTINELOPS_EVIDENCE_MODE=simulated \
  .venv/bin/python -m uvicorn xentinelops_incidents:app --host 127.0.0.1 --port 18088
```

With OPA running the current Rego policy, create a simulated incident. Open
it as `lab-requester`, generate the inventory preview, and copy its proposal
ID. Open the same incident in a second browser session as `lab-approver`.
Load the proposal by ID, review its diff and validations, then select
**Approve change**. The panel displays the reviewer, timestamp, base SHA,
and fingerprint from the saved approval.

The browser check approved proposal `3714e7c4-fa83-4296-8826-414661f8403f`
as `lab-approver` at `2026-12-17T01:14:03.078526Z`. The requester received
HTTP 403 on self-approval, and the second reviewer received HTTP 409 when
submitting a different fingerprint. Advancing `main` in a separate Git
fixture caused the console to report HTTP 409 and show a stale second
proposal, `1ee13296-8412-4389-915c-390f6b326ddb`. The shared workspace branch
and local `main` were left in place. After restarting Uvicorn, reading and
repeating the successful approval returned the identical saved record.

```bash
.venv/bin/python -m unittest discover -s tests -p test_infrastructure_proposals.py -v
```

## Publish an approved proposal as a draft PR

Publication is a separate action. OPA allows `infra.publish` only for the
reviewer recorded on the approval. The API loads the proposal and approval
from SQLite, rebuilds the change from the approved commit, and compares the
exact diff and SHA-256 against the saved records. The browser sends no
repository name, branch name, file contents, or GitHub credential.

Use a dedicated GitHub App installation identity for publication. Install
the app only on `bguevara2010/XentinelOps` and grant **Contents: read and
write** and **Pull requests: read and write**. Supply its installation
access token in a local file outside Git with mode 0600. Configure its path
when starting the API, alongside the existing approval, OPA, and SQLite
settings. The API reads the file for each attempt. Issue and replace the
short-lived token outside the API before it expires. The read-only GitHub
correlation client has no access to this configuration.

```bash
XENTINELOPS_GITHUB_PUBLISH_TOKEN_FILE=/path/outside/repository/github-publisher.token \
XENTINELOPS_APPROVAL_CREDENTIALS_FILE="$lab_dir/reviewers.json" \
XENTINELOPS_CHECKPOINT_DB="$lab_dir/incidents.sqlite3" \
XENTINELOPS_EVIDENCE_MODE=simulated \
  .venv/bin/python -m uvicorn xentinelops_incidents:app --host 127.0.0.1 --port 18088
```

Once real publication is authorized, open the approved proposal as the
recorded approver and select **Publish draft PR**. The client verifies the
remote `main` against the approved SHA immediately before branch creation
and again before the PR step. It creates
`xentinelops/proposal-<proposal-id>` from one commit whose parent is the
approved base and whose only tree change is the approved inventory file.
The draft targets `main`. The resulting branch, head SHA, PR number, and
URL are saved in SQLite and the console displays the PR link.

A retry first inspects the stable branch and its Git tree. It only reuses
an open draft in the same repository with the expected branch, head,
base, and contents. A different branch history or PR yields a conflict.
A lost response can yield HTTP 502 even when GitHub accepted the operation.
Reopen the same proposal and retry publication so the API can reconcile it
with GitHub. An outdated remote base returns HTTP 409. GitHub's branch and
PR endpoints are separate operations, so the API also checks the base
reported by the draft before saving the publication.

See the GitHub REST references for the required
[repository contents permissions](https://docs.github.com/en/rest/git/trees#create-a-tree)
and [draft pull request permissions](https://docs.github.com/en/rest/pulls/pulls#create-a-pull-request).

### Offline verification

```bash
docker compose -f infra/opa/compose.yaml up -d
docker compose -f infra/opa/compose.yaml restart
.venv/bin/python -m unittest discover -s tests -p test_github_publication.py -v
make check
```

The tests used the real API, SQLite, and local OPA with a simulated GitHub
HTTP transport. Publication stored draft PR #73 in the fixture and restored
it after the API restarted. Separate lost-response cases verified retry
after creating the branch and after creating the draft. Both converged on
one branch and one PR. The tests rejected a stale remote base, an
unapproved proposal, a publish request from the requester, and a
conflicting PR head or tree. These offline tests used a simulated GitHub credential and did not create
a branch or PR on GitHub. The subsequent live run is recorded below.

## Argo CD inventory baseline in Kind

The lab uses the upstream non-HA Argo CD **v3.6.7** manifests. The
[Argo CD compatibility matrix](https://argo-cd.readthedocs.io/en/stable/operator-manual/tested-kubernetes-versions/)
includes Kubernetes 1.35 for the 3.6 series. This lab ran on Kubernetes
v1.35.0. The pinned version is declared in
[the install overlay](../infra/argocd/install/kustomization.yaml).

Install the namespace and the pinned overlay before creating the AppProject
and Application.

```bash
k() { .tools/bin/kubectl --context kind-xentinelops "$@"; }
k apply -f infra/argocd/namespace.yaml
k apply --server-side -k infra/argocd/install
k -n argocd rollout status deployment/argocd-server
k -n argocd rollout status deployment/argocd-repo-server
k -n argocd rollout status statefulset/argocd-application-controller
k apply -f infra/argocd/inventory.yaml
```

The upstream installation includes cluster-level controller RBAC. The
AppProject limits this Application's source to `bguevara2010/XentinelOps`,
its destination to `xentinelops-demo` on the local cluster, and its
namespaced resource kinds to Deployment and Service. The directory include
rule selects exactly `infra/demo/inventory.yaml` from `main`. The
Application uses manual synchronization. The baseline sync used no prune
operation.

### Open the UI locally

```bash
k -n argocd port-forward --address 127.0.0.1 svc/argocd-server 18082:443
```

Open `https://127.0.0.1:18082/` and sign in as `admin`. The local lab uses
the default Argo CD TLS certificate. If you need the initial password,
retrieve it in your own terminal and keep it outside Git.

```bash
k -n argocd get secret argocd-initial-admin-secret -o jsonpath='{.data.password}' | base64 --decode
```

### Review and synchronize

With the matching v3.6.7 Argo CD CLI installed, use an isolated kubeconfig
so the CLI's core mode resolves the `argocd` namespace without changing
your normal Kubernetes context.

```bash
umask 077
argocd_lab=$(mktemp -d /tmp/xentinelops-argocd-XXXXXX)
k config view --raw --minify --flatten > "$argocd_lab/kubeconfig"
k --kubeconfig "$argocd_lab/kubeconfig" config set-context kind-xentinelops --namespace=argocd
a() {
  KUBECONFIG="$argocd_lab/kubeconfig" argocd "$@" --core \
    --kube-context kind-xentinelops --config "$argocd_lab/config"
}
a app get xentinelops-inventory --hard-refresh
base_sha=$(git ls-remote origin refs/heads/main | cut -f1)
a app diff xentinelops-inventory --revision "$base_sha"
```

Review the listed resources and diff before proceeding. The first-adoption
diff in this lab contained only the following tracking annotations.

```diff
+ argocd.argoproj.io/tracking-id: xentinelops-inventory:/Service:xentinelops-demo/inventory
+ argocd.argoproj.io/tracking-id: xentinelops-inventory:apps/Deployment:xentinelops-demo/inventory
```

Once the diff matches the reviewed scope, synchronize the exact reviewed
SHA. The Application's target remains `main`.

```bash
a app sync xentinelops-inventory --revision "$base_sha" --timeout 90
a app wait xentinelops-inventory --sync --health --operation --timeout 90
a app diff xentinelops-inventory --revision "$base_sha"
k -n xentinelops-demo get deployment inventory orders
k -n xentinelops-demo port-forward --address 127.0.0.1 svc/orders 18090:8000
# In another terminal:
curl -fsS -w '\nHTTP %{http_code}\n' http://127.0.0.1:18090/orders/demo-001
```

The manual sync succeeded at
`10549fc265eb008134ee5e6bbcf0928dbdd5cf4a`. Argo CD reported
`Synced` and `Healthy` for the Application and its two resources. The
post-sync Argo CD diff was empty, and the live Deployment and Service
specifications matched their pre-sync snapshots. Inventory and orders each
reported one desired, one ready, and one available replica. Orders returned
HTTP 200 and `{"sku":"demo-001","available":true}`. The local Argo CD UI
returned HTTP 200 over the loopback TLS forward. During that initial
baseline check, PR #10 was still open in draft state.

## Live request, publication, rollout, and rollback

The stored workflow for incident `652fc382-893d-401d-b03c-83e663b2490e`
used proposal `d5ccdb4f-526f-4d3f-b011-05ff08d3622f`. The requester
`lab-requester` proposed two replicas for the inventory Deployment. The
server selected `infra/demo/inventory.yaml` and validated the one-line
`spec.replicas` change against base commit
`10549fc265eb008134ee5e6bbcf0928dbdd5cf4a`. The stored diff SHA-256 was
`cb0345b4cc0f442e4323bcdf4264d2f0d482dd4da63ec70b40c5e2c95c6a51d5`.
A different reviewer, `lab-approver`, approved that commit and fingerprint
at 01:45:39 UTC on 2026-12-17.

The saved publication record points to [PR #10](https://github.com/bguevara2010/XentinelOps/pull/10)
on `xentinelops/proposal-d5ccdb4f-526f-4d3f-b011-05ff08d3622f`, with
head `9354dd1c86b957e415d28f0095895c7df7603806`. GitHub recorded the
PR creation at 01:46:03 UTC. The baseline Argo CD review observed it as a
draft. GitHub later recorded it as merged.

| Step on 2026-12-17 UTC | GitHub and Argo CD evidence | Inventory evidence |
| --- | --- | --- |
| Baseline | Argo CD synchronized `10549fc265eb008134ee5e6bbcf0928dbdd5cf4a` at 01:55:13. | One desired and one available replica. |
| Scale-up | [PR #10](https://github.com/bguevara2010/XentinelOps/pull/10) merged at 02:02:41. Argo CD recorded the manual sync of `bc6e25b64649f227635b1d8c40270c3e5c5f4fc8` at 02:03:27. | Kubernetes recorded the ReplicaSet scaling from one to two. Prometheus first sampled two desired replicas at 02:03:45 and two available replicas at 02:04:30 in the 15-second evidence series. |
| Revert | [PR #11](https://github.com/bguevara2010/XentinelOps/pull/11) merged at 02:06:20. Argo CD recorded the manual sync of `8c3acc4c60cbf7b87cbfe225c59861cc1cacf941` at 02:06:46. | Kubernetes recorded the ReplicaSet scaling from two to one. Prometheus sampled one desired and one available replica at 02:07:00. At close, inventory and orders each reported one ready and one available replica. |

At close, Argo CD reported `Synced` and `Healthy` at the exact GitHub
`main` SHA of the revert merge. The local `main` and Phase 09 branch
were fast-forwarded through the two merges. The manifest in the final
phase diff matches `origin/main` and retains `spec.replicas: 1`.

To inspect the synchronized history and live counts in Kind:

```bash
k -n argocd get application xentinelops-inventory -o json |
  jq '{revision:.status.sync.revision,sync:.status.sync.status,health:.status.health.status,history:.status.history}'
k -n xentinelops-demo get deployments inventory orders
git ls-remote origin refs/heads/main
```

The historic replica evidence came from the Prometheus range API with a
15-second step between 02:02:30 and 02:07:45 UTC. Use
`kube_deployment_spec_replicas{namespace="xentinelops-demo",deployment="inventory"}`
and
`kube_deployment_status_replicas_available{namespace="xentinelops-demo",deployment="inventory"}`
to inspect the two series while the local samples are retained.
