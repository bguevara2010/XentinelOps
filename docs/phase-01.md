# Phase 01 local Kubernetes

The `xentinelops` kind cluster was successfully recreated on 2026-12-10. The API reported that the single control-plane node was created at 21:19:19 UTC and was Ready on Kubernetes v1.35.0. The kind configuration disables the default CNI. Cilium 1.20.5 uses Kubernetes IPAM, keeps kube-proxy in place, and enables Hubble Relay.

## Smoke test

With the project tools on your PATH, run the following commands from the repository root. Apply the policy separately so the first HTTP request establishes a baseline.

```bash
kubectl --context kind-xentinelops -n kube-system rollout status deployment/coredns --timeout=90s
kubectl --context kind-xentinelops apply -f infra/smoke/namespace.yaml
kubectl --context kind-xentinelops apply -f infra/smoke/limit-range.yaml
kubectl --context kind-xentinelops apply -f infra/smoke/web.yaml -f infra/smoke/client.yaml
kubectl --context kind-xentinelops -n xentinelops-smoke rollout status deployment/web --timeout=120s
kubectl --context kind-xentinelops -n xentinelops-smoke wait --for=condition=Ready pod/client --timeout=120s
kubectl --context kind-xentinelops -n xentinelops-smoke exec client -- \
  nslookup web.xentinelops-smoke.svc.cluster.local

probe() {
  kubectl --context kind-xentinelops -n xentinelops-smoke exec client -- \
    wget -T 4 -S -O /dev/null http://web.xentinelops-smoke.svc.cluster.local/
}

probe
kubectl --context kind-xentinelops apply -f infra/smoke/deny-web-ingress.yaml
probe
kubectl --context kind-xentinelops delete -f infra/smoke/deny-web-ingress.yaml
probe
```

Allow a few seconds for policy updates to propagate and repeat the probe if needed. The policy selects the Nginx pods and permits no ingress. The policy was absent at the end of the test.

| Check | Observed result |
| --- | --- |
| CoreDNS | Deployment rollout completed with 2/2 replicas ready. BusyBox resolved the Service name to `10.96.37.84` using DNS server `10.96.0.10`. |
| LimitRange | BusyBox received default requests of `25m` CPU and `16Mi` memory and limits of `200m` CPU and `128Mi` memory. |
| HTTP before policy | `200 OK` at 21:23:58 UTC. |
| HTTP with policy | DNS resolved and the HTTP probe timed out after four seconds. BusyBox exited with code 1. |
| HTTP after policy removal | `200 OK` at 21:24:06 UTC. |

## Cilium and Hubble

The connectivity suite was rerun with `cilium --context kind-xentinelops connectivity test --flow-validation disabled`. It exited successfully and reported 79 successful tests and 307 actions, with 59 tests and 1 scenario skipped. The suite also logged that it could not connect to Relay at `127.0.0.1:4245` and disabled the Hubble telescope and flow validation.

The manual smoke test used a separate port-forward to Hubble Relay. Relay reported a healthy connection to 1/1 nodes. Hubble showed TCP traffic from BusyBox to the Nginx pod as `FORWARDED` before and after the policy, and `INGRESS DENIED` and `Policy denied DROPPED` while the policy was active. These observations cover the manual smoke test. Automated flow validation was disabled for the connectivity suite.
