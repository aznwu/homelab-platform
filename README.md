# homelab-platform

[![ansible-ci](https://github.com/aznwu/homelab-platform/actions/workflows/ansible-ci.yml/badge.svg)](https://github.com/aznwu/homelab-platform/actions/workflows/ansible-ci.yml)
[![platform-ci](https://github.com/aznwu/homelab-platform/actions/workflows/platform-ci.yml/badge.svg)](https://github.com/aznwu/homelab-platform/actions/workflows/platform-ci.yml)

A small Kubernetes platform on two 2013 Mac Pros, built, tested and delivered as code.

| Layer | Tool |
|---|---|
| OS | Rocky Linux 9 (minimal) |
| Config management | Ansible (`base`, `hardening`, `rke2`) |
| Kubernetes | RKE2 v1.35 (CIS profile, SELinux), RPM install, Traefik ingress |
| GitOps | Argo CD 3.6 — app of apps in `clusters/homelab/`, auto-sync + self-heal |
| Platform | local-path-provisioner, MetalLB (L2), cert-manager (homelab CA, `.lab` only) |
| Monitoring | kube-prometheus-stack (Prometheus, Grafana, Alertmanager) |
| CI | GitHub Actions: yamllint, ansible-lint, Molecule on Rocky 9; every Argo CD app rendered + kubeconform |

## Hardware

| Host | Role | IP |
|---|---|---|
| mac1 | Mac Pro 2013, 12 threads, 64 GB — RKE2 server (control plane + etcd) | 192.168.2.20 |
| mac2 | Mac Pro 2013, 12 threads, 64 GB — RKE2 agent (worker) | 192.168.2.21 |
| flux | MacBook Pro M1 Max — admin workstation | 192.168.2.10 |

## Layout

```
inventory/                 hosts and group_vars
playbooks/site.yml         applies all roles
playbooks/patch.yml        rolling OS patching (drain, update, reboot if needed, uncordon)
roles/base/                packages, chrony, timezone, SELinux enforcing, no swap
roles/hardening/           sshd drop-in, firewalld (off on RKE2 nodes)
roles/rke2/                RKE2 servers + agents: repos, CIS prerequisites, config, kubeconfig to flux
clusters/homelab/root.yaml parent Argo CD Application (app of apps)
clusters/homelab/apps/     one Argo CD Application per component, chart versions pinned here
platform/                  Helm values and manifests the Applications use
scripts/bootstrap-argocd.sh  one-time Argo CD install + handover to Git
scripts/render-apps.py     renders every Application like Argo CD does (used by CI)
molecule/default/          container tests for base + hardening
.github/workflows/         ansible-ci and platform-ci
```

## Usage (from flux)

Nodes (Ansible):

```bash
ansible-galaxy collection install -r requirements.yml
ansible-playbook playbooks/site.yml --check --diff     # dry run (asks for sudo password)
ansible-playbook playbooks/site.yml                    # apply
ansible-playbook playbooks/site.yml --tags rke2 --limit mac2   # (re)join one agent
export KUBECONFIG=~/.kube/homelab.yaml                 # written by the rke2 role
```

Patching (rolling, one node at a time, workers first):

```bash
ansible-playbook playbooks/patch.yml --check           # which nodes have updates pending
ansible-playbook playbooks/patch.yml                   # patch everything that needs it
ansible-playbook playbooks/patch.yml --limit mac2      # one node
```

For each node it checks for updates (no updates and no pending reboot = skipped, not
drained), drains it with `kubectl` from flux, runs `dnf update`, reboots only if
`dnf needs-restarting -r` says so, waits for the node to be Ready, uncordons it and waits
until no pods are Pending before the next node. The run refuses to start unless every node
is Ready, and any failure stops it, leaving that node cordoned for inspection.
RKE2 is never upgraded by patching (its repos are disabled outside the rke2 role).
While mac1 reboots, the Kubernetes API is down for a few minutes and Prometheus,
Grafana and Alertmanager pause (their volumes are local to mac1); workloads on mac2 keep running.

Cluster (GitOps): after the one-time `./scripts/bootstrap-argocd.sh`, **a push to `main` is
how the cluster changes**. Argo CD syncs automatically and reverts manual `kubectl` edits.

```bash
kubectl -n argocd get applications            # Synced / Healthy
```

To upgrade a component, change its `targetRevision` in `clusters/homelab/apps/<app>.yaml`,
let platform-ci go green, and merge.

UIs (add `192.168.2.20 grafana.lab argocd.lab` to `/etc/hosts` on flux):

- https://grafana.lab — admin password:
  `kubectl -n monitoring get secret grafana-admin -o jsonpath='{.data.admin-password}' | base64 -d`
- https://argocd.lab — admin password:
  `kubectl -n argocd get secret argocd-initial-admin-secret -o jsonpath='{.data.password}' | base64 -d`
- Prometheus / Alertmanager have no authentication, so they are not exposed:
  `kubectl -n monitoring port-forward svc/kube-prometheus-stack-prometheus 9090`

## Security notes

- CI runs **only on GitHub-hosted runners**; no self-hosted runners on this public repo.
  Fork pull request workflows require maintainer approval.
- Argo CD only **pulls** this public repo. It needs no GitHub credentials and nothing on
  GitHub can push into the cluster.
- Sync policy: automatic + self-heal; pruning on, but Namespaces and the Grafana volume carry
  `Prune=false,Delete=false`, and Prometheus/Alertmanager volumes come from StatefulSet
  templates that Argo CD never prunes. Child Applications have no deletion finalizer, so
  removing an app from Git orphans its resources instead of deleting them.
- The homelab root CA carries a **critical name constraint permitting only `.lab`**. A machine
  that trusts it cannot be fooled into accepting it for any real website, even if the CA key
  leaked. CI checks the constraint stays in place.
- No secrets live in this repo: kubeconfigs, keys, the Grafana and Argo CD passwords stay in
  the cluster or on flux.
- firewalld is disabled on the nodes because it conflicts with RKE2's Canal networking
  (RKE2 known issues). Canal manages the kernel firewall.
- RKE2 is pinned (`rke2_version` in `inventory/group_vars/rke2_cluster.yml`, shared by all
  nodes); its dnf repos are disabled outside the role, so `dnf update` never upgrades Kubernetes.
- One control-plane server on purpose: two servers cannot keep etcd quorum if either fails.
  The rke2 role refuses any server count other than 1, 3 or 5.
- Agents read the join token from a root-only file (`/etc/rancher/rke2/join-token`, via
  RKE2's `token-file`), copied from the server at run time; it never appears in Git,
  `config.yaml` or `--diff` output.
- The CIS profile enforces Pod Security `restricted` everywhere except `kube-system`.
  `platform/cluster-config/namespaces.yaml` grants `privileged` only to `local-path-storage`,
  `metallb-system` and `monitoring`, each with the reason next to it.
- CIS network policies in `kube-system` only allow DNS from outside the namespace;
  `platform/cluster-config/network-policies/` opens CoreDNS metrics to `monitoring` only.
- etcd and kube-proxy metrics are exposed; controller-manager and scheduler metrics stay on
  localhost to keep CIS checks 1.3.7 / 1.4.2 passing.
- local-path volumes live in `/var/lib/rancher/local-path`, labelled `container_file_t` by the
  rke2 role so pods can write there with SELinux enforcing.
- MetalLB hands out `192.168.2.240-249` (outside the router's DHCP pool).

## Roadmap

- [x] Phase 0 – Rocky 9 on mac1/mac2, SSH keys, firewalld
- [x] Phase 1 – repo, base/hardening roles, CI
- [x] Phase 2 – RKE2 single node (CIS profile) via Ansible
- [x] Phase 3a – Traefik ingress, etcd/kube-proxy metrics
- [x] Phase 3b – local-path-provisioner, MetalLB, cert-manager, kube-prometheus-stack
- [x] Phase 4 – Argo CD takes over (GitOps), `.lab`-constrained CA
- [x] Phase 5 – mac2 joins as agent
- [ ] Rolling OS patching playbook — *in progress*
- [ ] Phase 5b – Longhorn replicated storage
- [ ] Phase 6 – real workloads (CronJobs for personal bots)
