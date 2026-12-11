---
title: "KubeVision — Final Technical Report"
lang: en-US
---

```{=latex}
\begin{center}
{\sffamily\bfseries\LARGE KubeVision}\\[3pt]
{\sffamily\large An Image Classification Pipeline on Kubernetes — Final Technical Report}\\[2pt]
{\sffamily Milestone 3: Persistence and Full Integration}
\end{center}
\vspace{2pt}
\noindent\begin{tabular}{@{}ll@{}}
\textbf{Course:} & CSC 478 — Cloud Engineering \quad \textbf{Instructor:} Dr.\ Linh Ngo\\
\textbf{Student:} & Angeudy Brisita Perez (solo project: design, implementation, deployment, documentation)\\
\textbf{Submitted:} & December 2026\\
\textbf{Repository:} & \url{https://github.com/angeudybp/csc478-project}\\
\textbf{Deployment:} & 3-node RKE2 v1.36.5 cluster on the FABRIC testbed (site GPN); Minikube for development\\
\end{tabular}
\vspace{4pt}
\hrule
```

# 1. Overview

KubeVision is a web service that tells you what is in a photo. You upload a JPEG or PNG, either
from the browser page or with a command-line tool such as `curl`, and in under 0.2 seconds on the
test cluster you get back the model's best guess, how confident it is, and its next two guesses.
Uploads are not thrown away afterwards. Each photo is saved together with its result, so an old
prediction can be looked up by its ID, and both the original photo and the 224×224-pixel version
the model actually looked at can be downloaded. The downloads are named after what the model saw,
for example `samoyed-6211a8-original.jpg`.

The course project is about running software on a cluster, not about machine learning. So I used
a small model that was already trained (MobileNetV2, trained on ImageNet-1k, a standard set of
1,000 everyday categories; 14 MB) and spent my effort on how the system is split into parts, what
happens when one of those parts breaks, and measuring it. Each step of the pipeline runs in its
own set of containers, and the model step runs three copies on three different machines. On a
real three-machine cluster on the FABRIC research testbed, KubeVision:

- **answered all 75 uploads** sent while one of its model servers was deleted and replaced;
- **returned a clear error in 12 milliseconds** (HTTP 503, "service unavailable") instead of
  hanging when every model server was switched off, and worked again as soon as they came back;
- **shared 30 uploads, sent 10 at a time, across its three model servers as 8 / 9 / 13**, with
  no errors;
- **rebuilt itself from scratch with no manual steps** after everything was deleted and
  re-created, then passed all 18 API checks; and, new in this milestone,
- **keeps every image and prediction on permanent storage**, a shared network folder on one of
  the cluster machines, so the data is still there after the storage container is deleted, moved
  to another machine, or the whole application is torn down (§6).

This is a solo project. I designed the architecture; wrote the four back-end services (in Python,
with the FastAPI framework), the metrics helper and the React web page; built and published the
container images; wrote the Kubernetes configuration files and the FABRIC setup notebook; and
collected every number in this report with scripts that are in the repository
(`scripts/smoke.sh`, `scripts/evidence.sh`, `scripts/persistence.sh`). I have tried not to claim
anything those scripts did not actually measure.

**Terms used in this report.** Kubernetes has its own vocabulary. The terms in Table 1 come up
throughout; more specific ones are explained where they first appear.

| Term | What it means here |
|-----------------------|--------------------------------------------------------------------------|
| Container, image | A packaged program with everything it needs to run. The *image* is the package; a *container* is a running copy of it. |
| Kubernetes, cluster, node | Kubernetes is a system that starts, watches and restarts containers across a group of machines, the *cluster*. Each machine is a *node*. I used RKE2, one distribution of Kubernetes. |
| Pod | The smallest thing Kubernetes runs: one or more containers that are always placed together on the same node and can share files. |
| Deployment, replica | A *Deployment* tells Kubernetes "keep N identical pods of this program running." Each copy is a *replica*. If one dies, Kubernetes starts a replacement. |
| Service | A stable name for a group of pods, such as `inference-svc`. Other programs connect to the name, and Kubernetes hands each connection to one of the pods behind it. |
| Namespace | A named group of Kubernetes objects. Everything in KubeVision is in the `imgpipe` namespace. |
| `kubectl` | The command-line tool for giving Kubernetes instructions, for example `kubectl apply -f` (create from configuration files) and `kubectl delete -f` (remove them). |
| FABRIC, Minikube | FABRIC is a national research testbed where I reserved three virtual machines for the real deployment. Minikube is a one-machine Kubernetes for testing on a laptop. |

: Kubernetes terms used in this report.

# 2. Architecture recap

The system is four Deployments that call each other by their Service names (Figure 1). Every
upload takes the same path. It arrives at the **gateway**, the only part of the system that can be
reached from outside the cluster. The gateway turns away anything larger than 8 MB and anything
that is not really a JPEG or PNG; it checks the file's contents, not just its name. It then sends
the image to **preprocess**, which removes hidden metadata (such as camera details and location),
crops the centre square and shrinks it to the 224×224 pixels the model expects. The small image
goes to **inference**, which runs MobileNetV2 with ONNX Runtime, an engine for running trained
models quickly, and returns the three most likely labels. Finally the gateway saves the original,
the small image and the prediction through **storage**, and replies with the label, the top three
guesses, how long each step took, and the name of the inference pod that did the work. Looking up
an old result (`GET /api/v1/results/{id}`) or downloading an image
(`GET /api/v1/images/{id}?variant=original|processed`) only involves the gateway and storage.

```{=latex}
\begin{figure}[h]
\centering
\includegraphics[width=\linewidth]{../../diagrams/out/architecture.pdf}
\caption{The final architecture on the three-node FABRIC cluster. Solid arrows show an upload
(steps 1--5, with the number of replicas of each Deployment); the dashed arrow (R) shows a lookup,
which skips the AI steps. Only the gateway can be reached from outside the cluster (on port
30080), and the volume behind storage is the permanent storage added in Milestone 3 (\S6).}
\end{figure}
```

The architecture is the one I designed in Milestone 1. Table 2 shows what changed along the way
and why.

| M1 design | As built | Why |
|--------------------|------------------------------|--------------------------------------|
| One-machine Minikube | Three-machine RKE2 cluster on FABRIC, set up with the course's Ansible playbooks (automated setup scripts); Minikube still used for testing | The course deploys on FABRIC, and with three machines you can actually see replicas spread out, recover from failures, and keep data when storage moves between machines |
| Fake model until M3 | Real MobileNetV2 from M2 onward; the fake mode (`MOCK_MODE=1`) is kept only for unit tests | Real labels make the demo meaningful |
| No web page | A React upload page served by the gateway at `/` | Easier to demonstrate, and there is still only one way in from outside |
| Storage created automatically by Minikube's default StorageClass | One fixed volume on node1's shared NFS folder, linked by name (§6) | RKE2 has no default StorageClass (no automatic way to create storage); a fixed volume also makes it clear where the data lives |
| 15 s time limit when the gateway calls inference | Plus a 2 s limit on opening the connection | With every model server off, requests waited the full 15 s before failing; now they fail in about 10 ms |
| Connection reuse not decided | A new connection for each call to another service | Kubernetes spreads *connections*, not individual requests, so reusing one connection sent every request to the same replica |
| Preprocess memory limit 256 MiB | 384 MiB | A photo at the 40-megapixel maximum needs about 120 MB of memory once it is decoded |

: Changes from the Milestone 1 design.

# 3. How the pods are grouped, and the sidecar

Each step of the pipeline is its own Deployment because each one breaks, grows and changes for
different reasons. The gateway spends most of its time waiting on the network. Preprocessing is
heavy on the CPU and is the step most likely to change if the model changes. Inference holds the
model in memory and is the first step to run out of capacity when traffic grows. Storage is the
only part that keeps data.

Table 3 also lists each container's resource *requests* and *limits*. A request is the amount of
CPU and memory Kubernetes sets aside for the container when it picks a node to run it on; a limit
is the most the container is allowed to use. CPU is counted in cores (0.25 is a quarter of a
core) and memory in MiB (one MiB is about a million bytes).

| Deployment | Replicas | Containers | CPU / memory: request → limit | Why it is grouped this way |
|-------------|-------|--------------|--------------------------|--------------------------------|
| `gateway` | 1 | gateway | 0.05 / 64 MiB → 0.5 / 256 MiB | The single front door that coordinates each request; it keeps no data, so it could run more copies freely |
| `preprocess` | 2 | preprocess | 0.05 / 64 MiB → 0.5 / 384 MiB | Heavy on CPU, so it is kept apart from the network-bound gateway; two copies so one can fail |
| `inference` | **3** | inference + **metrics-exporter** sidecar | 0.25 / 256 MiB → 1 / 768 MiB; sidecar 0.02 / 32 MiB → 0.1 / 128 MiB | Keeps no data and does the most expensive work, so this is the part that gets scaled up |
| `storage` | 1 | storage | 0.05 / 64 MiB → 0.5 / 256 MiB | The only part that keeps data; exactly one copy, so there is a single writer (§6) |

: Pods. Every container runs as an ordinary user (UID 10001) rather than as the administrator (root), and has the two health checks described below.

**The sidecar.** A *sidecar* is a small helper container that runs in the same pod as the main
program. Each inference pod has one, called `metrics-exporter`. After every request, the model
server writes one line to a log file: the time, the request's ID, how long it took and whether
it worked. The file lives on an `emptyDir`, a scratch folder that exists only as long as the pod
does and that both containers in the pod can see. The sidecar reads each new line and publishes
the number of requests, the number of errors, and two response times: p50 (half of all requests
were faster than this) and p95 (95% were faster). It publishes them on port 9100 in the format
used by Prometheus, a widely used monitoring system.

The sidecar has to share the pod for two reasons. An `emptyDir` can only be shared inside one pod,
and the numbers must describe *this particular* replica: comparing the three replicas' counts is
how I showed that the work was being shared between them. It also keeps all the metrics code out
of the model server. The downside is that the counts are kept in memory and start again from zero
if the pod restarts, and there is no Prometheus server collecting them. I read them by hand with
`kubectl port-forward`, which connects a port on my machine to a pod, and `curl`.

**Health checks and resources.** Kubernetes regularly asks each container two questions. The
*liveness* check (`/healthz`) asks "are you still working?" and restarts the container if the
answer is no. The *readiness* check (`/readyz`) asks "can you take requests yet?" and keeps traffic
away until the answer is yes. Inference only reports ready once the model has finished loading, so
a new replica never receives a request it cannot answer. ONNX Runtime is limited to one processing
thread per replica, so three replicas on one 4-core machine do not fight over the CPU. Each one
reserves a quarter of a core and 256 MiB, and the limits stop any one replica from starving the
others. Finally, a *topology spread constraint*, a rule asking Kubernetes to put replicas on
different nodes, places the three copies on separate machines when it can. It is a preference
rather than a strict rule (`ScheduleAnyway`), so everything still runs on one-machine Minikube. On
FABRIC the three replicas landed on node1, node2 and node3.

# 4. Services and routing

Table 4 lists the four Services. Three of them are *ClusterIP* Services, which can only be reached
from inside the cluster. The gateway's is a *NodePort* Service, which opens the same port (30080)
on every node so that clients outside the cluster can reach it.

| Service | Type | Ports | Who uses it |
|----------------|-----------|--------------|------------------------------------------|
| `gateway-svc` | **NodePort** | 8080 → **30080** | Users, through an SSH tunnel to a node (FABRIC) or the Minikube address |
| `preprocess-svc` | ClusterIP | 8081 | The gateway only |
| `inference-svc` | ClusterIP | 8082, 9100 | The gateway (8082); me, through port-forward, for metrics (9100) |
| `storage-svc` | ClusterIP | 8083 | The gateway only, so stored photos never have a public address |

: Services. There is exactly one way in from outside.

Cloud providers offer a *LoadBalancer* Service type that gets a public address automatically.
Neither FABRIC nor Minikube provides one, so such a Service would sit in the `Pending` state
forever. A fixed NodePort works on both and keeps the same address when the application is torn
down and rebuilt. FABRIC machines can only be reached through a *bastion*, a guarded gateway
machine, so the setup notebook opens an *SSH tunnel* (an encrypted connection that forwards a port
from one machine to another) from the course container to `192.168.1.1:30080`, and the web page is
opened at `http://localhost:3000`. Inside the cluster, the gateway calls the other parts by their
Service names (for example `http://inference-svc:8082`), so pods can move between nodes without
any configuration changes.

**Three routing details that mattered.** First, *kube-proxy*, the Kubernetes component that
forwards traffic sent to a Service, picks a pod once per *connection*, not once per request. At
first the gateway kept one connection open and reused it, so every request went to the same
inference replica. It now opens a new connection for each call, and that is what produces the even
split in §5. Second, when a Service has no ready pods behind it, a new connection does not fail
straight away; it just hangs. So a 2-second limit on opening the connection now comes before the
15-second limit on waiting for an answer, and a step with nothing running fails quickly with
`503 UPSTREAM_UNAVAILABLE`. Third, every request carries an ID (`X-Request-Id`) that all four
services write to their logs, so a single upload can be followed through all of them with
`kubectl logs`.

# 5. Scaling and self-healing results

*Scaling* means changing how many replicas are running; *self-healing* means Kubernetes replacing
a pod that died without anyone stepping in. All numbers below come from one run of
`scripts/evidence.sh fabric` on the FABRIC cluster on October 23, 2026 (RKE2 v1.36.5, three
Ubuntu 22.04 virtual machines with 4 cores and 8 GB of memory each). The full output is saved in
`docs/evidence/m2/fabric/`. The test IDs (T1–T13) refer to the test plan in the Milestone 1
report.

| Test | What I did | Result |
|--------------|------------------------------|------------------------------------------------|
| T10 Scaling | Changed inference to 1 replica, then back to 3 (`kubectl scale`) | 1 of 1, then 3 of 3 ready; the new replicas were placed on node2 and node3 |
| T9 Self-healing | Deleted one inference pod while sending an upload every quarter of a second | Kubernetes noticed the missing pod and created a replacement immediately; both of its containers were running 1 s later. **All 75 uploads succeeded** (HTTP 200) |
| T8 Step switched off | Set inference to 0 replicas, then uploaded | **A clear 503 error in 0.012 s**; success in 0.046 s after setting it back to 3 |
| T10/T13 Load balancing | 30 uploads, 10 at a time | All 30 succeeded; the three replicas handled **8 / 9 / 13** of them. Each sidecar's count agreed (8 / 9 / 14; the extra one is from the T8 check). Model time per request: p50 12.6–14.3 ms, p95 18.9–25.9 ms |
| T12 Rebuild | Deleted everything (`kubectl delete -f`), then re-created it (`kubectl apply -f`) | Every Deployment was ready within seconds (the images were already downloaded). The first upload worked 23 s later, once kube-proxy had set up routing for the new Services; API checks **18 of 18** |
| T1–T7 API | `scripts/smoke.sh` through the NodePort | 18 of 18 passed: normal uploads (PNG and JPEG); a 12 MB file refused as too large (413); a 7.5 MB file accepted in 0.19 s; text, GIF and SVG files refused as the wrong type (415); an empty upload refused (400); an unknown ID not found (404) |

: Results on FABRIC.

The terminal output below is from T9. It shows the deleted pod shutting down and its replacement
starting on the same node; `2/2` means both containers in the pod, the model server and its
sidecar, are running.

```{=latex}
\begin{small}
```
```
$ kubectl -n imgpipe get pods -l app.kubernetes.io/component=inference -o wide --watch
inference-89c6d59d5-6hgdm   2/2   Terminating         0   5s    10.42.1.18   node3
inference-89c6d59d5-rz27n   0/2   ContainerCreating   0   0s    <none>       node3
inference-89c6d59d5-rz27n   1/2   Running             0   1s    10.42.1.19   node3
inference-89c6d59d5-rz27n   2/2   Running             0   1s    10.42.1.19   node3
Uploads during the deletion, by HTTP status:      75 200
```
```{=latex}
\end{small}
```

Two caveats apply. The response times are for one small test image (a 177 KB PNG) on an otherwise
idle cluster, so this was not a load test. And the 23-second wait after the rebuild was kube-proxy
catching up, not the application being slow to start. This Milestone 2 run also took place before
I added the resource limits in this milestone, so `scripts/persistence.sh` checks requests,
limits, actual usage (`kubectl top`) and restarts again with the limits in place (§6, step 4).

# 6. Persistence design and verification

*Persistence* means the data outlives the programs that wrote it. Containers are meant to be
disposable, and Kubernetes deletes and re-creates them all the time, so the photos and predictions
have to live somewhere outside every container.

**What is stored.** Each upload produces three files and one line in an index. The storage service
writes each file under a temporary name and then renames it, so a crash halfway through never
leaves a half-written file behind.

```{=latex}
\begin{small}
```
```
/data/originals/<yyyy>/<mm>/<dd>/<imageId>.<jpg|png>   original upload, byte for byte (0.1-8 MB)
/data/processed/<yyyy>/<mm>/<dd>/<imageId>.jpg         224x224 model input (~20 KB)
/data/results/<imageId>.json                           prediction record: labels, scores, model, timings
/data/index/manifest.jsonl                             append-only, one line per upload (gallery listing)
```
```{=latex}
\end{small}
```

**Where it lives.** In Milestone 2, `/data` was an `emptyDir`, the scratch folder described in §3.
It survived a container restart but disappeared along with the pod. Milestone 3 replaces it with
permanent storage, which Kubernetes describes with two objects (Figure 2):

- A **PersistentVolume (PV)** describes a real piece of storage; here, a folder on a network share.
- A **PersistentVolumeClaim (PVC)** is a request to use storage: "I need 2 GiB that one node at a
  time can write to." Kubernetes *binds* the claim to a matching volume, and the pod only ever
  refers to the claim.

The storage itself is NFS (Network File System), a standard way for one machine to share a folder
with others over the network. The course's NFS playbook makes node1 share its `/opt/data` folder
with the cluster's private network (`192.168.1.0/24`), and KubeVision's volume is the subfolder
`/opt/data/kubevision`. Because that folder sits outside every pod and every node can reach it,
the storage pod can be replaced or moved and still find its data.

```{=latex}
\begin{figure}[h]
\centering
\begin{tikzpicture}[font=\sffamily\small, >=Stealth,
  box/.style={draw, rounded corners=2pt, align=center, inner sep=4pt, minimum height=1.05cm},
  lbl/.style={font=\sffamily\scriptsize, align=center}]
\node[box, fill=white] (pod) {\textbf{storage pod}\\ any node (node1/2/3)\\ mounts \texttt{/data}};
\node[box, right=1.0cm of pod, fill=blue!4] (pvc) {\textbf{PVC}\\ \texttt{storage-data-pvc}\\ 2 Gi · RWO};
\node[box, right=1.0cm of pvc, fill=blue!4] (pv) {\textbf{PV}\\ \texttt{storage-data-pv}\\ \textbf{Retain} · no class};
\node[box, right=1.0cm of pv, fill=yellow!10] (nfs) {\textbf{node1} NFS export\\ \texttt{192.168.1.1:}\\ \texttt{/opt/data/kubevision}};
\draw[->, thick] (pod) -- node[lbl, above]{claims} (pvc);
\draw[->, thick] (pvc) -- node[lbl, above]{binds} (pv);
\draw[->, thick] (pv) -- node[lbl, above]{mounts} (nfs);
\end{tikzpicture}
\caption{How the storage pod reaches its data on FABRIC. The files live in node1's NFS share, so
the storage pod can be replaced or moved to any node and still find them. On Minikube only the PV
is different: it points at a folder on the single machine (a \texttt{hostPath} volume, in
\texttt{storage/minikube/}).}
\end{figure}
```

These are the design decisions and the reasons for them:

- **One fixed volume, linked by name.** Kubernetes can create volumes on demand through a
  *StorageClass*, a recipe for making new storage automatically. RKE2 does not come with one, and
  a fixed volume also makes it obvious where the bytes are. The claim asks for no StorageClass
  (`storageClassName: ""`) and names the volume it wants (`volumeName: storage-data-pv`), and the
  volume names the claim it belongs to (`claimRef`). Together, these mean no other claim can take
  the volume and Kubernetes cannot quietly swap in a different one.
- **NFS rather than a folder on one node.** A `hostPath` volume, a plain folder on whichever node
  the pod runs on, would tie the data to that one machine. NFS can be reached from all three
  nodes, so Kubernetes is free to run storage anywhere.
- **Keeping data through a full teardown.** The volume's *reclaim policy* is `Retain`, which means
  deleting the claim never deletes the files. `kubectl delete -f storage/` removes Kubernetes'
  record of the volume but not the folder, and re-applying creates a fresh record that points at
  the same folder. That way the course's two requirements, rebuilding cleanly with `delete -f` and
  `apply -f` and keeping the data, both hold at once.
- **Only one writer.** The volume is *ReadWriteOnce* (RWO in Figure 2), meaning one node at a time
  may write to it, and storage runs as a single replica. Its update strategy is `Recreate`:
  Kubernetes stops the old pod before starting the new one, so two copies never write at the same
  time and no file locking is needed. The cost is a few seconds while storage restarts during
  which uploads cannot be saved.
- **File permissions.** The storage container runs as user 10001, not as root. On NFS, the usual
  Kubernetes setting for fixing folder ownership (`fsGroup`) has no effect, and the share
  deliberately treats root as an unprivileged user ("root squash"). So the folder is created once,
  owned by user 10001, as a step in the setup notebook
  (`sudo install -d -o 10001 -g 10001 -m 0750 /opt/data/kubevision`). The share is mounted with the
  `hard` option, so if NFS is unreachable for a moment, writes wait and retry instead of failing.
- **Code that copes with restarts.** The storage service keeps nothing in memory that it cannot
  rebuild. If it does not already know where a file is, it searches the dated folders, so a
  brand-new pod can serve everything the old one wrote without any warm-up step.

**Deploying it** takes one more folder on the same command:
`kubectl apply -f deployments/ -f services/ -f storage/`.

**How I verified it.** The script `scripts/persistence.sh fabric` runs from the setup notebook and
saves its output in `docs/evidence/m3/fabric/`. It uploads three images through the NodePort (the
test PNG twice, and a 7.5 MB image close to the size limit) and records each one's ID and label,
plus a SHA-256 checksum of the original and of the 224-pixel image. A checksum is a fingerprint of
a file's exact bytes: if even one byte changes, the checksum changes. After each disruption the
script downloads every record and both images again through the gateway and compares them with
what it recorded:

1. **The volume.** `kubectl get pv,pvc` shows both as `Bound` (the claim is attached to the
   volume), and inside the pod the list of mounted file systems (`/proc/mounts`) shows node1's NFS
   share mounted at `/data`.
2. **Storage pod deleted and moved.** The node running storage is *cordoned* (marked so that no new
   pods may start there) and the pod is deleted, so its replacement has to start on a *different*
   node. Then all three uploads are checked again.
3. **Full teardown.** `kubectl delete -f deployments/ -f services/ -f storage/` removes the
   namespace, the claim and the volume record. While nothing is running, the files are listed
   directly on node1's share. Then everything is re-created and the three uploads are checked
   again.
4. **Resources and monitoring.** Requests and limits for each pod, live usage (`kubectl top`),
   restart counts and the reason for each container's last stop (to catch `OOMKilled`, which means
   a container was stopped for using more memory than its limit), plus gateway and storage logs and
   the sidecar metrics.

| Step | Storage pod (node) | Result |
|------------------------------|------------------------------|----------------------|
| Before any restart | \pending{storage-… (node?)} | \pending{3 of 3 intact} |
| Pod deleted, node cordoned | \pending{→ storage-… (node?)} | \pending{3 of 3 intact} |
| `delete -f` + `apply -f` everything | \pending{→ storage-… (node?)} | \pending{3 of 3 intact} |

: Persistence results on FABRIC. "Intact" means the prediction record comes back with the same label and both images have the same SHA-256 checksum as when they were uploaded.

# 7. Known limitations and future work

- **One storage writer.** Storage is a single replica on a ReadWriteOnce volume, so uploads fail
  with a 503 error for the few seconds a storage pod takes to restart, and storage cannot be
  scaled out to handle more traffic. *Next step:* an object store such as MinIO (a self-hosted
  file store that works like Amazon S3, itself kept on permanent volumes) or a small database for
  the prediction records, either of which would allow several storage replicas.
- **The NFS server is a single point of failure.** If node1 goes down, the shared folder goes with
  it, and so does the cluster's control plane (the part of Kubernetes that makes the decisions),
  because node1 is also the RKE2 server. *Next step:* storage that keeps copies on several
  machines, such as Longhorn or Ceph, and a separate machine for storage.
- **The client waits for every step.** Each upload waits until all four steps have finished. Under
  heavy load, requests would time out rather than wait their turn. *Next step:* accept the upload,
  return a job ID straight away, and process the jobs from a queue.
- **Metrics that nothing collects.** The sidecars publish metrics, but nothing gathers them, and
  the counts reset when a pod restarts. *Next step:* a Prometheus server to collect them, and a
  HorizontalPodAutoscaler (a Kubernetes feature that adds or removes replicas automatically) on
  inference, driven by those metrics or by CPU use. The resource requests added in this milestone
  are what an autoscaler needs in order to work.
- **Manual outside access.** The web page is reached through an SSH tunnel to a NodePort because
  FABRIC has no load balancer. *Next step:* an Ingress controller (a front door that routes web
  traffic and handles HTTPS encryption) plus user logins. Today anyone who can reach the port can
  upload images and view every stored one.
- **No clean-up of old data.** Data keeps growing until the 2 GiB volume is full. *Next step:* a
  scheduled job (a Kubernetes CronJob) that deletes old uploads, and an alert when space runs low.
- **Measured, not load-tested.** The results in §5 come from small scripted runs on an idle
  cluster. I make no claim about how the system performs under sustained heavy traffic.

# Appendix: reproducing the results

Everything in this report can be reproduced. On FABRIC, run `fabric/kubevision.ipynb` in the
course container: it reserves the machines, installs RKE2 and NFS, deploys KubeVision, opens the
tunnel and collects the evidence. These are the same steps done by hand on node1:

```{=latex}
\begin{small}
```
```
sudo install -d -o 10001 -g 10001 -m 0750 /opt/data/kubevision    # folder owned by UID 10001
kubectl apply -f deployments/ -f services/ -f storage/
GATEWAY_URL=http://192.168.1.1:30080 scripts/smoke.sh              # API tests, 18 checks
GATEWAY_URL=http://192.168.1.1:30080 scripts/evidence.sh fabric    # scaling, self-healing, rebuild
GATEWAY_URL=http://192.168.1.1:30080 scripts/persistence.sh fabric # persistence, resources, logs
# Clean teardown and rebuild (the data on the NFS share survives):
kubectl delete -f deployments/ -f services/ -f storage/
kubectl apply  -f deployments/ -f services/ -f storage/
```
```{=latex}
\end{small}
```
