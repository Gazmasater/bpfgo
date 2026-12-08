#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
export PATH="/usr/local/go/bin:$PATH"
export KUBECONFIG="${KUBECONFIG:-$PWD/../kind-go-lab/.kube/config-linux}"
export CGO_ENABLED=0 GOMAXPROCS=2
mkdir -p bin results
case "${1:-status}" in
  build)
    go generate ./...
    go test -p 2 ./...
    go build -p 2 -trimpath -ldflags='-s -w' -o bin/bpfgo-linux .
    docker build -f deploy/Dockerfile.kind -t bpfgo:stage4 .
    ;;
  deploy)
    kind load docker-image bpfgo:stage4 --name go-lab
    kubectl -n go-lab create configmap bpfgo-groups --from-file=groups.json=deploy/groups.json --dry-run=client -o json | kubectl apply -f -
    kubectl apply -f deploy/kubernetes.yaml
    kubectl -n go-lab rollout restart daemonset/bpfgo
    kubectl -n go-lab rollout status daemonset/bpfgo --timeout=120s
    ;;
  forward)
    exec kubectl -n go-lab port-forward --address 127.0.0.1 svc/bpfgo 19464:9464
    ;;
  status)
    kubectl -n go-lab get daemonset/bpfgo
    curl --fail --silent --show-error http://127.0.0.1:19464/pods
    ;;
  snapshot)
    output="results/snapshot-$(date +%Y%m%d-%H%M%S)"
    mkdir "$output"
    curl -fsS http://127.0.0.1:19464/pods > "$output/pods.json"
    curl -fsS http://127.0.0.1:19464/metrics > "$output/metrics.prom"
    curl -fsS http://127.0.0.1:19464/groups > "$output/groups.json"
    kubectl -n go-lab get pods,services,endpointslices -o json > "$output/kubernetes.json"
    echo "Saved: $output"
    ;;
  tcpcheck)
    go build -p 2 -trimpath -ldflags='-s -w' -o bin/tcpcheck-linux ./cmd/tcpcheck
    docker build -f deploy/Dockerfile.tcpcheck -t bpfgo-tcpcheck:stage2 .
    kind load docker-image bpfgo-tcpcheck:stage2 --name go-lab
    kubectl -n go-lab delete job tcpcheck --ignore-not-found=true
    kubectl apply -f deploy/tcpcheck.yaml
    kubectl -n go-lab wait --for=condition=complete job/tcpcheck --timeout=100s
    kubectl -n go-lab logs job/tcpcheck
    ;;
  *) echo "Usage: bash monitor.sh {build|deploy|forward|status|snapshot|tcpcheck}" >&2; exit 2 ;;
esac
