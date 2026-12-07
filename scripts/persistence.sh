#!/usr/bin/env bash
# Capture the Milestone 3 evidence: the storage volume, data surviving a storage pod deletion
# (moved to another node when there is one), data surviving a full teardown and re-apply, and
# resource requests/limits, usage, logs and metrics.
#
#   GATEWAY_URL=http://<node-ip>:30080 scripts/persistence.sh [cluster-name]
#
# Each step's commands and output are saved to docs/evidence/m3/<cluster-name>/NN-*.txt
# (cluster-name defaults to "minikube"; use "fabric" for the submitted run). The stack must be
# deployed with the storage/ manifests first (see the README). Uploads carry source=test.
set -euo pipefail

NS=imgpipe
CLUSTER="${1:-minikube}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="$ROOT/docs/evidence/m3/$CLUSTER"
: "${GATEWAY_URL:?Set GATEWAY_URL to the gateway NodePort, e.g. http://<node-ip>:30080}"
GATEWAY_URL="${GATEWAY_URL%/}"
STORAGE=app.kubernetes.io/component=storage
if [[ "$CLUSTER" == minikube ]]; then
  STORAGE_MANIFESTS=(-f "$ROOT/storage/31-storage-pvc.yaml" -f "$ROOT/storage/minikube/")
  NFS_DIR=""
else
  STORAGE_MANIFESTS=(-f "$ROOT/storage/")
  NFS_DIR=/opt/data/kubevision   # Exists on node1 (the NFS server), where the runbook runs this.
fi

WORK="$(mktemp -d)"
BG_PIDS=()
CORDONED=""
cleanup() {
  for pid in "${BG_PIDS[@]}"; do kill "$pid" 2>/dev/null || true; done
  [[ -n "$CORDONED" ]] && kubectl uncordon "$CORDONED" >/dev/null 2>&1 || true
  rm -rf "$WORK"
}
trap cleanup EXIT
python3 "$ROOT/scripts/make-test-images.py" "$WORK/in"
mkdir -p "$OUT"

LOG=/dev/null
step() {  # step <file-stem> <title>: start a new evidence file
  LOG="$OUT/$1.txt"
  printf '# %s\n# cluster: %s   captured: %s\n' "$2" "$CLUSTER" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$LOG"
  printf '\n=== %s ===\n' "$2"
}
say() { printf '\n%s\n' "$*" | tee -a "$LOG"; }
run() {  # run <cmd...>: echo the command like a terminal, then its output
  printf '\n$ %s\n' "$*" | tee -a "$LOG"
  "$@" 2>&1 | tee -a "$LOG"
}
json() {  # json <file> <python expression on d>
  python3 -c "import json,sys; d=json.load(open(sys.argv[1])); print($2)" "$1"
}
sha() { sha256sum "$1" | cut -c1-16; }
storage_pod() { kubectl -n "$NS" get pods -l "$STORAGE" --field-selector=status.phase=Running \
                  -o jsonpath='{.items[0].metadata.name}'; }
storage_node() { kubectl -n "$NS" get pods -l "$STORAGE" -o jsonpath='{.items[0].spec.nodeName}'; }
wait_storage() {
  kubectl -n "$NS" rollout status deploy/storage --timeout=180s >/dev/null
  kubectl -n "$NS" wait --for=condition=Ready pod -l "$STORAGE" --timeout=120s >/dev/null
}

# verify <gateway-url>: every upload from step 01 is still served, byte for byte.
verify() {
  local url="$1" ok=0 total=0 id label exp_orig exp_proc
  printf '\n%-28s %-22s %-8s %-18s %-18s\n' imageId label result original processed | tee -a "$LOG"
  while read -r id label exp_orig exp_proc; do
    total=$((total + 1))
    local code got_label o p
    code="$(curl -s -m 10 -o "$WORK/r.json" -w '%{http_code}' "$url/api/v1/results/$id")"
    got_label="$( [[ "$code" == 200 ]] && json "$WORK/r.json" 'd["label"].replace(" ", "_")' || echo -)"
    curl -s -m 20 -o "$WORK/o.bin" "$url/api/v1/images/$id?variant=original" || true
    curl -s -m 20 -o "$WORK/p.bin" "$url/api/v1/images/$id?variant=processed" || true
    o="$( [[ "$(sha "$WORK/o.bin")" == "$exp_orig" ]] && echo "same sha256" || echo DIFFERENT)"
    p="$( [[ "$(sha "$WORK/p.bin")" == "$exp_proc" ]] && echo "same sha256" || echo DIFFERENT)"
    printf '%-28s %-22s %-8s %-18s %-18s\n' "$id" "$got_label" "$code" "$o" "$p" | tee -a "$LOG"
    [[ "$code" == 200 && "$got_label" == "$label" && "$o" == "same sha256" && "$p" == "same sha256" ]] \
      && ok=$((ok + 1))
  done < "$WORK/ids.txt"
  say "RESULT: $ok of $total uploads intact (prediction record, original and 224 px image)."
  [[ "$ok" -eq "$total" ]]
}

# wait_gateway <url>: after a rebuild, wait until the gateway answers and storage is reachable.
wait_gateway() {
  local first
  first="$(head -1 "$WORK/ids.txt" | cut -d' ' -f1)"
  for _ in $(seq 90); do
    [[ "$(curl -s -m 5 -o /dev/null -w '%{http_code}' "$1/api/v1/results/$first")" == 200 ]] && return 0
    sleep 1
  done
  say "Gateway did not serve $first within 90 s"
}

# --- 00: the volume -------------------------------------------------------------------------
step 00-volume "The PersistentVolume, its claim, and where the storage pod mounts it"
run kubectl get pv storage-data-pv -o wide
run kubectl -n "$NS" get pvc storage-data-pvc -o wide
run kubectl -n "$NS" get pods -l "$STORAGE" -o wide
pod="$(storage_pod)"
run kubectl -n "$NS" exec "$pod" -- df -h /data
run kubectl -n "$NS" exec "$pod" -- sh -c 'grep " /data " /proc/mounts'

# --- 01: write --------------------------------------------------------------------------------
step 01-write "Upload three images and record what was stored"
: > "$WORK/ids.txt"
for f in sample.png sample.png near-limit.png; do
  code="$(curl -s -m 60 -o "$WORK/up.json" -w '%{http_code}' -F "file=@$WORK/in/$f" -F source=test \
          "$GATEWAY_URL/api/v1/images")"
  [[ "$code" == 200 ]] || { say "Upload of $f failed: HTTP $code"; cat "$WORK/up.json"; exit 1; }
  id="$(json "$WORK/up.json" 'd["imageId"]')"
  label="$(json "$WORK/up.json" 'd["label"].replace(" ", "_")')"
  curl -s -m 20 -o "$WORK/p.bin" "$GATEWAY_URL/api/v1/images/$id?variant=processed"
  echo "$id $label $(sha "$WORK/in/$f") $(sha "$WORK/p.bin")" >> "$WORK/ids.txt"
  say "POST /api/v1/images ($f, $(stat -c %s "$WORK/in/$f") bytes) -> HTTP $code, imageId $id, label $label"
done
say "Expected sha256 (first 16 hex digits) of each original as uploaded and of the 224 px image:"
tee -a "$LOG" < "$WORK/ids.txt"
pattern="$(cut -d' ' -f1 "$WORK/ids.txt" | paste -sd'|')"
printf '\n$ kubectl -n %s exec %s -- find /data -type f | grep -E "<the three ids>"\n' "$NS" "$pod" | tee -a "$LOG"
kubectl -n "$NS" exec "$pod" -- find /data -type f 2>&1 | { grep -E "$pattern" || true; } | sort | tee -a "$LOG"
run kubectl -n "$NS" exec "$pod" -- wc -l /data/index/manifest.jsonl
say "Read back before any restart:"
verify "$GATEWAY_URL"

# --- 02: delete the storage pod (moved to another node if possible) ----------------------------
step 02-pod-deletion "Delete the storage pod; the replacement mounts the same volume and serves the same data"
old_pod="$(storage_pod)"
old_node="$(storage_node)"
run kubectl -n "$NS" get pods -l "$STORAGE" -o wide
if [[ "$(kubectl get nodes --no-headers | wc -l)" -gt 1 ]]; then
  say "Cordon $old_node so the replacement has to start on a different node (NFS is reachable from all)."
  run kubectl cordon "$old_node"
  CORDONED="$old_node"
fi
run kubectl -n "$NS" delete pod "$old_pod"
wait_storage
run kubectl -n "$NS" get pods -l "$STORAGE" -o wide
if [[ -n "$CORDONED" ]]; then
  run kubectl uncordon "$CORDONED"
  CORDONED=""
fi
say "Storage pod: $old_pod on $old_node  ->  $(storage_pod) on $(storage_node)"
verify "$GATEWAY_URL"

# --- 03: tear everything down and re-apply ---------------------------------------------------------
step 03-rebuild "kubectl delete -f everything, then kubectl apply -f: earlier uploads are still there"
run kubectl delete -f "$ROOT/deployments/" -f "$ROOT/services/" "${STORAGE_MANIFESTS[@]}" --wait=true
run kubectl get pv storage-data-pv || true      # NotFound: the PV object is gone, not the data
run kubectl get ns "$NS" || true
if [[ -n "$NFS_DIR" ]] && sudo -n true 2>/dev/null && sudo -n test -d "$NFS_DIR"; then
  say "Nothing of KubeVision is running, but the files are still on the NFS share on node1:"
  run sudo -n find "$NFS_DIR" -maxdepth 2
  printf '\n$ sudo find %s -type f | grep -E "<the three ids>"\n' "$NFS_DIR" | tee -a "$LOG"
  sudo -n find "$NFS_DIR" -type f | { grep -E "$pattern" || true; } | sort | tee -a "$LOG"
fi
run kubectl apply -f "$ROOT/deployments/" -f "$ROOT/services/" "${STORAGE_MANIFESTS[@]}"
for d in gateway preprocess inference storage; do
  run kubectl -n "$NS" rollout status "deploy/$d" --timeout=300s
done
run kubectl get pv storage-data-pv
run kubectl -n "$NS" get pvc,pods -o wide
# The Services were re-created; go through a port-forward so this works on any cluster.
kubectl -n "$NS" port-forward svc/gateway-svc 18080:8080 >/dev/null 2>&1 &
BG_PIDS+=($!)
for _ in $(seq 40); do curl -s -o /dev/null http://127.0.0.1:18080/healthz && break; sleep 0.25; done
wait_gateway http://127.0.0.1:18080
verify http://127.0.0.1:18080

# --- 04: resources, usage, logs and metrics ----------------------------------------------------------
step 04-resources "Resource requests/limits, live usage, logs and sidecar metrics"
run kubectl -n "$NS" get pods -o custom-columns='POD:.metadata.name,NODE:.spec.nodeName,CONTAINER:.spec.containers[*].name,CPU_REQ:.spec.containers[*].resources.requests.cpu,CPU_LIM:.spec.containers[*].resources.limits.cpu,MEM_REQ:.spec.containers[*].resources.requests.memory,MEM_LIM:.spec.containers[*].resources.limits.memory'
say "Traffic so usage and metrics have something to show: 20 uploads, 5 at a time."
seq 20 | xargs -P 5 -I{} curl -s -o /dev/null -m 35 -F "file=@$WORK/in/sample.png" -F source=test \
  http://127.0.0.1:18080/api/v1/images
sleep 20   # metrics-server samples every 15 s
if kubectl top nodes >/dev/null 2>&1; then
  run kubectl top nodes
  run kubectl -n "$NS" top pods --containers
else
  say "kubectl top: no metrics API on this cluster (Minikube: minikube addons enable metrics-server)."
fi
run kubectl -n "$NS" get pods -o custom-columns='POD:.metadata.name,RESTARTS:.status.containerStatuses[*].restartCount,LAST_TERMINATION:.status.containerStatuses[*].lastState.terminated.reason'
run kubectl -n "$NS" logs deploy/gateway --tail=6
run kubectl -n "$NS" logs deploy/storage --tail=6
pod="$(kubectl -n "$NS" get pods -l app.kubernetes.io/component=inference -o jsonpath='{.items[0].metadata.name}')"
kubectl -n "$NS" port-forward "pod/$pod" 19100:9100 >/dev/null 2>&1 &
BG_PIDS+=($!)
for _ in $(seq 20); do curl -s -o /dev/null http://127.0.0.1:19100/healthz && break; sleep 0.25; done
printf '\n$ kubectl -n %s port-forward pod/%s 19100:9100 & curl localhost:19100/metrics\n' "$NS" "$pod" | tee -a "$LOG"
curl -s http://127.0.0.1:19100/metrics | grep -v '^#' | tee -a "$LOG"

printf '\nEvidence written to %s\n' "$OUT"
