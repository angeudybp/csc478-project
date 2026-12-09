#!/usr/bin/env bash
# Build the five KubeVision images.
#
#   scripts/build-images.sh --minikube   build locally, then load into Minikube (local development)
#   scripts/build-images.sh --push       build locally and push to GHCR (for the FABRIC cluster)
#   scripts/build-images.sh              build into the local Docker daemon only
#
# --push needs a one-time `docker login ghcr.io` with a token that has write:packages,
# and the packages set to public so cluster nodes can pull without a secret.
#
# Each image gets the tag its manifest in deployments/ asks for, so what is built is what gets
# deployed (gateway and storage are 0.3.0, the rest 0.2.0). TAG=x.y.z overrides it for all five.
set -euo pipefail

REGISTRY="${REGISTRY:-ghcr.io/angeudybp}"
SERVICES=(gateway preprocess inference metrics-sidecar storage)
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SRC="$ROOT/services-src"

manifest_tag() {  # manifest_tag <service>: the tag deployments/ uses for that image
  grep -ho "kubevision-$1:[^\"[:space:]]*" "$ROOT"/deployments/*.yaml | head -1 | cut -d: -f2
}

mode="${1:-local}"
case "$mode" in
  --minikube | --push | local) ;;
  *) echo "usage: $0 [--minikube | --push]" >&2; exit 2 ;;
esac

for svc in "${SERVICES[@]}"; do
  tag="${TAG:-$(manifest_tag "$svc")}"
  [[ -n "$tag" ]] || { echo "no image tag for $svc in deployments/" >&2; exit 1; }
  image="$REGISTRY/kubevision-$svc:$tag"
  echo "==> $image"
  docker build -q -t "$image" -f "$SRC/$svc/Dockerfile" "$SRC" >/dev/null
  case "$mode" in
    --push) docker push -q "$image" ;;
    # `minikube image load` works with any Minikube runtime (docker or containerd),
    # unlike `minikube docker-env`, which only supports the docker runtime.
    --minikube) minikube image load --overwrite "$image" ;;
  esac
done

echo "Built ${#SERVICES[@]} images${mode:+ ($mode)}"
