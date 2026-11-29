#!/usr/bin/env bash
# One-time bootstrap: install Argo CD with Helm and hand the cluster over to Git.
# After this, change the cluster by pushing to main. Safe to re-run.
set -euo pipefail

cd "$(dirname "$0")/.."

EXPECTED_CONTEXT="homelab"
ARGOCD_APP="clusters/homelab/apps/argocd.yaml"

log() { printf '\n\033[1;34m==> %s\033[0m\n' "$*"; }
die() { printf '\033[1;31mERROR: %s\033[0m\n' "$*" >&2; exit 1; }

for bin in kubectl helm; do
  command -v "$bin" >/dev/null || die "$bin is not installed (brew install $bin)"
done

ctx="$(kubectl config current-context 2>/dev/null || true)"
[[ "$ctx" == "$EXPECTED_CONTEXT" ]] || \
  die "kubectl context is '${ctx:-none}', expected '${EXPECTED_CONTEXT}'. Run: export KUBECONFIG=~/.kube/homelab.yaml"

# Single source of truth for the Argo CD chart version: its own Application manifest.
ARGOCD_CHART_VERSION="$(awk '/chart: argo-cd/{f=1} f && /targetRevision:/{print $2; exit}' "$ARGOCD_APP")"
[[ -n "$ARGOCD_CHART_VERSION" ]] || die "could not read the argo-cd chart version from $ARGOCD_APP"

log "Namespaces (Pod Security labels)"
kubectl apply -f platform/cluster-config/namespaces.yaml

if kubectl -n argocd get deployment argocd-server >/dev/null 2>&1; then
  log "Argo CD already installed - it manages itself from Git, skipping Helm"
else
  log "Installing Argo CD (chart ${ARGOCD_CHART_VERSION})"
  helm repo add argo https://argoproj.github.io/argo-helm --force-update >/dev/null
  helm repo update argo >/dev/null
  extra=()
  if ! kubectl get crd servicemonitors.monitoring.coreos.com >/dev/null 2>&1; then
    echo "  Prometheus Operator CRDs not present yet - installing without ServiceMonitors"
    extra+=(--set server.metrics.serviceMonitor.enabled=false
            --set controller.metrics.serviceMonitor.enabled=false
            --set repoServer.metrics.serviceMonitor.enabled=false)
  fi
  helm upgrade --install argocd argo/argo-cd \
    --version "${ARGOCD_CHART_VERSION}" \
    --namespace argocd \
    --values platform/argocd/values.yaml \
    ${extra[@]+"${extra[@]}"} \
    --wait --timeout 10m
fi

log "Handing the cluster to Git (app of apps)"
kubectl apply -f clusters/homelab/root.yaml

# Releases installed earlier with Helm are now owned by Argo CD. Remove only Helm's
# release records (Secrets) so `helm` and Argo CD never both manage them.
# Running workloads are NOT touched - this does not uninstall anything.
log "Removing old Helm release records (workloads untouched)"
for pair in local-path-storage/local-path-provisioner cert-manager/cert-manager \
            metallb-system/metallb monitoring/kube-prometheus-stack argocd/argocd; do
  ns="${pair%%/*}"; rel="${pair##*/}"
  kubectl -n "$ns" delete secret -l "owner=helm,name=${rel}" --ignore-not-found
done

log "Done"
cat <<'MSG'
Watch Argo CD take over (all should reach Synced / Healthy within ~10 minutes):
  kubectl -n argocd get applications -w

Argo CD UI:
  1) Add to /etc/hosts on flux:   192.168.2.20  argocd.lab
  2) Admin password:              kubectl -n argocd get secret argocd-initial-admin-secret -o jsonpath='{.data.password}' | base64 -d; echo
  3) Open:                        https://argocd.lab   (user: admin)
MSG
