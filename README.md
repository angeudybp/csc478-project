# KubeVision --- Image Classification Pipeline on Kubernetes

CSC 478 (Cloud Engineering) course project. A four-service image classification pipeline on
Kubernetes: upload an image to one public endpoint, get back a predicted label from MobileNetV2,
and retrieve the original image, the processed image, and the prediction afterwards by ID.
It is deployed on a 3-node RKE2 cluster on [FABRIC](https://portal.fabric-testbed.net) and
developed locally on Minikube.

> **Name:** the project is **KubeVision**. The Milestone 1 report was submitted under the earlier
> name KubeBalancer. It has since been revised (October 23, 2026) to use the new name, an overview
> that matches the classification premise, and RKE2 on FABRIC as the deployment target; the
> architecture it describes is otherwise unchanged.

## Status

| Milestone | Scope | State |
|---|---|---|
| **M1 --- Architecture** | Design only: components, Services, API contracts, persistence plan, risk and test plan | **Complete** --- see [`docs/report/Milestone1-Report.pdf`](docs/report/Milestone1-Report.pdf) |
| **M2 --- Core implementation** | Deployments, Services, sidecar, scaling and self-healing. No persistence | **Complete on FABRIC** --- see [`docs/evidence/m2/fabric/`](docs/evidence/m2/fabric/) |
| **M3 --- Persistence and demo** | PV/PVC, resource requests/limits, persistence verification, demo video, final report | **Implemented** (`storage/`, limits in `deployments/`); FABRIC persistence run and demo video pending. Report: [`docs/report/Final-Report.pdf`](docs/report/Final-Report.pdf) |

## Architecture at a glance

Four Deployments in the `imgpipe` namespace, wired together by Service DNS names:

| Deployment | Replicas | Containers | Service | Role |
|---|---|---|---|---|
| `gateway` | 1 | gateway | `gateway-svc` **NodePort 30080** | The only external entrypoint. Validates uploads (8 MB, JPEG/PNG), calls the other services in order, serves the web UI and the retrieval API |
| `preprocess` | 2 | preprocess | `preprocess-svc` ClusterIP 8081 | Strips metadata, crops and resizes to 224×224 |
| `inference` | **3** | inference + **metrics-exporter sidecar** | `inference-svc` ClusterIP 8082, 9100 | MobileNetV2 (ImageNet-1k) on ONNX Runtime |
| `storage` | 1 | storage | `storage-svc` ClusterIP 8083 | Saves the original, the 224 px image and the prediction on the `storage-data-pvc` PersistentVolumeClaim (NFS on FABRIC) |

An upload flows **gateway → preprocess → inference → storage**, and the response carries the label,
the top 3 classes, per-hop timings, and which inference replica served it. Every container has
liveness (`/healthz`) and readiness (`/readyz`) probes; inference is ready only after the model has
loaded.

## Repository layout

```
deployments/         Namespace and the four Deployments (00-namespace.yaml, 10-13-*.yaml)
services/            The four Services (20-23-*-svc.yaml)
storage/             M3 persistence: the NFS PersistentVolume (FABRIC) and its claim; minikube/ has a hostPath PV
services-src/        Source and Dockerfile for each service; gateway/ui/ is the React web UI
scripts/             build-images.sh, smoke.sh (API tests), evidence.sh (M2 evidence), persistence.sh (M3 evidence)
fabric/              FABRIC deployment: runbook notebook, course Ansible templates, image fallback (see fabric/README.md)
docs/evidence/m2/    Captured command output, per cluster (minikube/, fabric/)
docs/evidence/m3/    Persistence and resource evidence, per cluster
docs/report/         Milestone 1 report (.docx + PDF) and the final report (Final-Report.pdf; source in final/)
docs/diagrams/       Mermaid diagram sources (.mmd) and rendered diagrams in out/
```

## Deploy

The manifests are numbered so one command creates the namespace first. On FABRIC:

```bash
sudo install -d -o 10001 -g 10001 -m 0750 /opt/data/kubevision   # once, on node1 (the NFS server)
kubectl apply -f deployments/ -f services/ -f storage/
kubectl -n imgpipe get deploy,pods,svc
kubectl get pv && kubectl -n imgpipe get pvc                       # storage-data-pvc should be Bound
```

Tear down and rebuild with no manual steps (test T12). Stored images and predictions survive, because
they live on the NFS share, not in the cluster:

```bash
kubectl delete -f deployments/ -f services/ -f storage/
kubectl apply  -f deployments/ -f services/ -f storage/
```

The images must be available to the cluster first. Deleting only `deployments/` would also delete the
claim (it lives in the namespace) and leave the PV `Released`; include `storage/` so the PV is
re-created too.

### On FABRIC (the submitted deployment)

Publish the images to GHCR (`scripts/build-images.sh --push`, then make the packages public), then
run the runbook [`fabric/kubevision.ipynb`](fabric/kubevision.ipynb) in the course's local FABRIC
environment. It creates three VMs on a private network, installs RKE2 (one server, two agents) with
the course's Ansible playbooks, runs the `kubectl apply` above, runs the smoke test, and opens an SSH
tunnel to the gateway. Step-by-step walkthrough: [`fabric/MIGRATION.md`](fabric/MIGRATION.md);
reference and troubleshooting: [`fabric/README.md`](fabric/README.md).

### On Minikube (local development)

```bash
minikube start --driver=docker
scripts/build-images.sh --minikube        # builds the five images and loads them into Minikube
minikube ssh -- sudo install -d -o 10001 -g 10001 -m 0750 /data/kubevision
kubectl apply -f deployments/ -f services/ -f storage/31-storage-pvc.yaml -f storage/minikube/
kubectl -n imgpipe rollout status deploy/inference
```

## Access the external Service

`gateway-svc` is a **NodePort** Service on port **30080**: the only way into the cluster. Neither
Minikube nor an RKE2 cluster on FABRIC has a cloud load balancer, so a `LoadBalancer` Service would stay
`Pending`. The other three Services are ClusterIP and unreachable from outside.

| Cluster | Gateway URL |
|---|---|
| FABRIC | Run the runbook's tunnel cell (an SSH tunnel through the bastion from the course container to `192.168.1.1:30080`), then use **http://localhost:3000** |
| Minikube (VM driver, or Docker driver with a routable node IP) | `http://$(minikube ip):30080` |
| Minikube with Docker Desktop | `minikube service gateway-svc -n imgpipe --url` and keep that terminal open; use the URL it prints |

Open the gateway URL in a browser for the upload UI. After a photo is classified it marks the
square the model saw, shows the route the request took (per-hop timings and the inference replica
that served it), and offers both images as downloads named after the label, e.g.
`samoyed-6211a8-original.jpg` and `samoyed-6211a8-model-input-224px.jpg`. Earlier photos stay in a
gallery with the same downloads. Or use the API:

```bash
curl -F "file=@dog.jpg" http://localhost:3000/api/v1/images       # classify
curl http://localhost:3000/api/v1/results/<imageId>                # fetch a stored result
curl -OJ "http://localhost:3000/api/v1/images/<imageId>?variant=processed&download=1"   # the 224x224 model input
curl -OJ "http://localhost:3000/api/v1/images/<imageId>?variant=original&download=1"    # the original photo
```

Run the API test suite (the M2 cases from the M1 test matrix) against any cluster:

```bash
GATEWAY_URL=http://localhost:3000 scripts/smoke.sh       # 18 checks
```

## Evidence of scaling and self-healing

`scripts/evidence.sh <cluster>` runs every check below and saves each command with its output to
`docs/evidence/m2/<cluster>/`. **The submitted run is on FABRIC**
([`docs/evidence/m2/fabric/`](docs/evidence/m2/fabric/), October 23, 2026): 75 of 75 uploads returned 200
while an inference pod was deleted and replaced, a scaled-to-zero tier answered 503 in 0.012 s, 30
uploads split 8 / 9 / 13 over the three replicas, and the rebuild passed 18 / 18 smoke checks. The
results are summarised in §5 of the [final report](docs/report/Final-Report.pdf); screenshots are in
[`docs/screenshots/`](docs/screenshots/). The excerpts below are from the earlier **Minikube** run
([`docs/evidence/m2/minikube/`](docs/evidence/m2/minikube/)).

**Everything deployed** ([`01-overview.txt`](docs/evidence/m2/minikube/01-overview.txt)): four
Deployments, inference at 3/3 with two containers per pod, one NodePort and three ClusterIP Services.

```
$ kubectl -n imgpipe get deploy,pods,svc
NAME                         READY   UP-TO-DATE   AVAILABLE   CONTAINERS
deployment.apps/gateway      1/1     1            1           gateway
deployment.apps/inference    3/3     3            3           inference,metrics-exporter
deployment.apps/preprocess   2/2     2            2           preprocess
deployment.apps/storage      1/1     1            1           storage

NAME                             READY   STATUS    RESTARTS   AGE
pod/gateway-84b58b65bb-jb2v7     1/1     Running   0          17s
pod/inference-789b7c667b-94wv5   2/2     Running   0          17s
pod/inference-789b7c667b-96rvs   2/2     Running   0          17s
pod/inference-789b7c667b-pwr59   2/2     Running   0          17s
pod/preprocess-9f76f8758-gq8v5   1/1     Running   0          17s
pod/preprocess-9f76f8758-lpcm5   1/1     Running   0          17s
pod/storage-6994967474-xkr5k     1/1     Running   0          17s

NAME                     TYPE        CLUSTER-IP       PORT(S)
service/gateway-svc      NodePort    10.99.242.197    8080:30080/TCP
service/inference-svc    ClusterIP   10.106.114.142   8082/TCP,9100/TCP
service/preprocess-svc   ClusterIP   10.106.116.200   8081/TCP
service/storage-svc      ClusterIP   10.101.44.1      8083/TCP
```

**Scaling** ([`02-scaling.txt`](docs/evidence/m2/minikube/02-scaling.txt)): inference scaled from
3 to 1 and back to 3.

```
$ kubectl -n imgpipe scale deploy/inference --replicas=1
$ kubectl -n imgpipe get deploy/inference
NAME        READY   UP-TO-DATE   AVAILABLE
inference   1/1     1            1

$ kubectl -n imgpipe scale deploy/inference --replicas=3
$ kubectl -n imgpipe get deploy/inference
NAME        READY   UP-TO-DATE   AVAILABLE
inference   3/3     3            3
```

**Self-healing** ([`03-self-healing.txt`](docs/evidence/m2/minikube/03-self-healing.txt)): one
inference pod deleted while uploads ran every 0.25 s. The ReplicaSet created `2v9rs` immediately
and it was `2/2 Running` within 2 s; **all 73 uploads during the deletion returned 200**.

```
$ kubectl -n imgpipe delete pod inference-789b7c667b-777c4
$ kubectl -n imgpipe get pods -l app.kubernetes.io/component=inference --watch
NAME                         READY   STATUS              RESTARTS   AGE
inference-789b7c667b-2v9rs   0/2     ContainerCreating   0          0s
inference-789b7c667b-777c4   2/2     Terminating         0          8s
inference-789b7c667b-hwsvf   2/2     Running             0          8s
inference-789b7c667b-pwr59   2/2     Running             0          26s
inference-789b7c667b-2v9rs   1/2     Running             0          2s
inference-789b7c667b-2v9rs   2/2     Running             0          2s
```

**Also captured:**

| Check | Result | File |
|---|---|---|
| Inference scaled to 0 (T8) | Gateway answers `503 UPSTREAM_UNAVAILABLE` in 2.01 s instead of hanging; 200 again after scaling back | [`04-scale-to-zero.txt`](docs/evidence/m2/minikube/04-scale-to-zero.txt) |
| Load balancing, 30 uploads 10 at a time (T10, T13) | All 200; served 12 / 10 / 8 by the three replicas; each sidecar's `/metrics` agrees (p50 ≈ 9--10 ms) | [`05-load-balancing.txt`](docs/evidence/m2/minikube/05-load-balancing.txt) |
| `kubectl delete -f` + `kubectl apply -f` (T12) | Stack back with no manual steps; smoke test 18/18 | [`06-rebuild.txt`](docs/evidence/m2/minikube/06-rebuild.txt) |

## Persistence (Milestone 3)

The storage service writes everything under `/data`:

```
/data/originals/<yyyy>/<mm>/<dd>/<imageId>.<jpg|png>   original upload, byte for byte
/data/processed/<yyyy>/<mm>/<dd>/<imageId>.jpg         224x224 model input
/data/results/<imageId>.json                           prediction record
/data/index/manifest.jsonl                             one line per upload (gallery listing)
```

`/data` is the claim `storage-data-pvc` (2 Gi, ReadWriteOnce), bound by name to the static PV
`storage-data-pv` on node1's NFS export `192.168.1.1:/opt/data/kubevision`
([`storage/`](storage/)). Because the bytes live on NFS, the storage pod can be deleted or moved to any
node and still finds them. The PV is `Retain`, and `kubectl delete -f storage/` removes only the PV
*object*; re-applying it binds the same directory again. NFS ignores `fsGroup`, so the directory is
created once for the container's UID 10001 (the runbook does it). Storage stays at one replica with
the `Recreate` strategy, so there is only ever one writer.

**Verification** (`scripts/persistence.sh fabric`, run from the runbook; output in
`docs/evidence/m3/fabric/`): upload three images and record the SHA-256 of each original and 224 px
image; then (1) cordon the storage pod's node and delete the pod so the replacement starts elsewhere,
and (2) `kubectl delete -f` and `kubectl apply -f` the whole stack, listing the files on node1's share
while nothing is running. After each step every record and image is fetched again through the gateway
and must match (`RESULT: 3 of 3 uploads intact`). The script also records resource requests/limits,
`kubectl top`, restart reasons, logs and sidecar metrics. By hand:

```bash
ID=$(curl -s -F "file=@dog.jpg" http://localhost:3000/api/v1/images | python3 -c 'import json,sys; print(json.load(sys.stdin)["imageId"])')
kubectl -n imgpipe delete pod -l app.kubernetes.io/component=storage
kubectl -n imgpipe rollout status deploy/storage
curl http://localhost:3000/api/v1/results/$ID          # same record as before
```

## Resource requests and limits

| Container | Request (CPU / memory) | Limit (CPU / memory) |
|---|---|---|
| inference | 0.25 / 256 Mi | 1 / 768 Mi |
| metrics-exporter (sidecar) | 0.02 / 32 Mi | 0.1 / 128 Mi |
| gateway, storage | 0.05 / 64 Mi | 0.5 / 256 Mi |
| preprocess | 0.05 / 64 Mi | 0.5 / 384 Mi |

Inference runs ONNX Runtime on one thread per replica, so three replicas fit on one 4-core node.

## Sidecar rationale

Each inference pod runs a **metrics-exporter** sidecar next to the model server. The model server
appends one JSON line per request to a file on an `emptyDir` volume the two containers share, and
the sidecar turns it into Prometheus metrics (request count, errors, p50/p95 latency) on port 9100.
It has to live in the same pod because a shared `emptyDir` only exists within one pod, and because
metrics must describe *this* replica: comparing the three replicas' counts is what shows the
Service is spreading load, while the model server itself stays free of metrics code.

## Tests

- **Unit tests** (70, pytest): `docker run --rm -v "$PWD/services-src:/src" -w /src python:3.11-slim sh -c "pip install -q -r requirements-dev.txt && pytest -q"`
- **API smoke test** (18 checks: happy path, retrieval, label-named downloads, 413/415/400/404 cases, UI): `scripts/smoke.sh`
- **Operational evidence** (scaling, self-healing, scale-to-zero, load balancing, rebuild): `scripts/evidence.sh`

Uploads made by the scripts carry `source=test`, so the web UI lists only real uploads.

## Deviations from the Milestone 1 design

The M1 column is the design as originally submitted on October 5, 2026; the revised report already
reflects the first two rows and the name change.

| M1 design | As built (M2/M3) | Why |
|---|---|---|
| Single-node Minikube | 3-node RKE2 on FABRIC, built with the course's Ansible playbooks (Minikube kept for development) | The course deploys on FABRIC; more than one node also makes replica spreading and self-healing visible |
| Images loaded with `minikube image load` | Images on GHCR (`ghcr.io/angeudybp/kubevision-*`, tags as in `deployments/`); `fabric/load-images.sh` as fallback | FABRIC nodes need a registry |
| Mock inference in M2, real model in M3 | Real MobileNetV2 (`mobilenetv2-12`, ONNX Model Zoo) already in M2; `MOCK_MODE=1` kept for unit tests | Ahead of schedule: real labels make the demo meaningful |
| No UI | React web UI served by the gateway at `/` | Easier demonstration; still one external Service |
| Project name KubeBalancer | KubeVision | The system classifies images; the name now says so |
| Storage on a PVC (default StorageClass) | M2: `emptyDir`. M3: static NFS PV on node1's share, bound by name | RKE2 has no default StorageClass; NFS lets the storage pod run on any node |
| Resource limits (§3.7) | As designed, except preprocess at 384 Mi instead of 256 Mi | A photo at the 40-megapixel decode cap needs ~120 MB as raw RGB |
| Gateway → inference timeout 15 s | Plus a 2 s connect timeout | A Service with no endpoints dropped connections, so a scaled-to-zero tier took 15 s to fail; it now fails in about 2 s |
| (not specified) | Gateway opens a new connection per downstream call | kube-proxy balances per connection; a reused connection sent every request to one replica |
