# Lab 2: the webshop on OpenShift (Developer Sandbox)

**Goal:** build the three services *inside* OpenShift, deploy them with a PostgreSQL database, add liveness and
readiness probes and watch what they do, and finally let the **HorizontalPodAutoscaler** scale order-service up and
down under a JMeter load test.

**Prerequisites:** [Lab 1](lab1-local.md) (you know the services), `oc` and JMeter installed. Run every command from
the `cloud_lab` folder.

---

## Step 0: get a free OpenShift cluster

1. Go to <https://sandbox.redhat.com>, log in with (or create) a free Red Hat account and start the
   **Developer Sandbox**. On the first start you verify your phone number with an SMS code.
2. Launch **OpenShift**. The web console opens; you own one project (namespace) called `<username>-dev`.
3. Top right, click your user name → **Copy login command** → **Display Token**, and copy the
   `oc login --token=... --server=...` line into your terminal.

```bash
oc login --token=sha256~xxxxx --server=https://api.sandbox-xx.xxxx.p1.openshiftapps.com:6443
oc whoami
oc project                                   # Using project "<username>-dev" ...
oc get quota                                 # the resource limits of your sandbox
```

> **Sandbox rules.** The sandbox is free for 30 days and can be renewed afterwards; your project is then **deleted**, so
> keep everything in Git. You have no cluster-admin rights, and idle applications are scaled down after several hours.
> Everything in this lab fits into the sandbox quota.

`oc` accepts every `kubectl` command (`oc get pods`, `oc logs`, `oc apply -f`, …) and adds OpenShift-specific ones
(`oc new-build`, `oc start-build`, `oc set probe`, `oc expose`, …).

---

## Step 1: the database

```bash
oc apply -f openshift/00-postgres.yaml
oc get pods -w                               # wait for postgres-... 1/1 Running, then Ctrl+C
```

Look at `openshift/00-postgres.yaml`: a **Secret** with the credentials (the services will read the same Secret), a
**PersistentVolumeClaim** for the data, a **Deployment** with `strategy: Recreate` (never two database Pods on one
volume) and a **Service** called `postgres`, which is the host name the services connect to.

```bash
oc get secret,pvc,deploy,svc
oc rsh deploy/postgres psql -d webshop -c '\l'      # a shell command inside the Pod
```

In the web console switch to the **Developer** perspective → **Topology**: the database appears as a circle. Keep this
view open in a browser tab during the whole lab.

---

## Step 2: build the images in the cluster

The images are built by OpenShift itself from the Dockerfiles of Lab 1, so you need no registry account and the CPU
architecture of your laptop does not matter.

```bash
for s in catalog-service inventory-service order-service; do
  oc new-build --name=$s --binary --strategy=docker
done

oc start-build catalog-service   --from-dir=app/catalog-service   --follow
oc start-build inventory-service --from-dir=app/inventory-service --follow
oc start-build order-service     --from-dir=app/order-service     --follow
```

What happened?

* `oc new-build --binary --strategy=docker` created a **BuildConfig** (how to build: from uploaded files, with the
  Dockerfile) and an **ImageStream** (where the result goes: the internal registry of the cluster).
* `oc start-build --from-dir` uploaded the folder and ran the Docker build in a build Pod. `--follow` streams its log.

```bash
oc get bc,builds,is
oc set image-lookup catalog-service inventory-service order-service
```

`oc set image-lookup` lets the Deployments refer to the image by its short name (`order-service:latest`); OpenShift
replaces it with the full address of the ImageStream in the internal registry.

> **Did you know?** OpenShift can also build without a Dockerfile: `oc new-app python~https://github.com/<you>/<repo>
> --context-dir=cloud_lab/app/catalog-service` detects the language and builds the image with *Source-to-Image* (S2I).

---

## Step 3: deploy the services

```bash
oc apply -f openshift/10-catalog-service.yaml \
         -f openshift/20-inventory-service.yaml \
         -f openshift/30-order-service.yaml
oc get pods -w                               # three new Pods, 1/1 Running
oc get routes
```

Read `openshift/30-order-service.yaml`. It has three objects:

| Object | Purpose |
| --- | --- |
| **Deployment** | runs the Pods: image, environment (`envFrom` the Secret + `DB_HOST`, the other services' URLs, `FRAUD_CHECK_ROUNDS`), CPU and memory **requests and limits** |
| **Service** | a stable name (`order-service`) and virtual IP in front of the Pods; also the load balancer between replicas |
| **Route** | OpenShift's way to publish a Service on a public https address (the Kubernetes equivalent is Ingress) |

Notice that the services find each other by Service name: `http://catalog-service:8080`.

Save the addresses in shell variables (repeat this in every new terminal):

```bash
export CATALOG=https://$(oc get route catalog-service -o jsonpath='{.spec.host}')
export INVENTORY=https://$(oc get route inventory-service -o jsonpath='{.spec.host}')
export ORDER=https://$(oc get route order-service -o jsonpath='{.spec.host}')
echo $ORDER
```

---

## Step 4: test the system

```bash
curl -s $CATALOG/products
curl -s $INVENTORY/stock/1
curl -s -X POST $ORDER/orders -H 'Content-Type: application/json' -d '{"customerId": 1, "productId": 4, "quantity": 1}'
curl -s $ORDER/orders
curl -s $ORDER/fraud-check                   # how long is one fraud check on this cluster?
```

Look around:

```bash
oc logs deploy/order-service                 # gunicorn access log
oc logs deploy/catalog-service | grep schema
oc rsh deploy/postgres psql -d webshop -c '\dn'
oc rsh deploy/postgres psql -d webshop -c 'select id, product_name, served_by from ordering.orders'
```

In **Topology** click order-service: the side panel shows the Pods, the build, the Service and the Route.

**Question 1.** The inventory Route is public. Should it be? In the book only the order and catalog APIs are published.
Delete the inventory Route (`oc delete route inventory-service`) and check that ordering still works. Why does it?

---

## Step 5: life without probes

Scale catalog-service to two replicas and call it a few times; the `pod` field shows the replica that answered:

```bash
oc scale deployment/catalog-service --replicas=2
oc get pods -l app=catalog-service
for i in $(seq 8); do curl -s $CATALOG/; echo; done
```

Now break the liveness of one replica (the Route sends the request to one of them; note its name):

```bash
curl -s -X POST $CATALOG/admin/live/off
curl -s -i $CATALOG/health/live              # repeat until you hit the broken replica: 500
oc get pods -l app=catalog-service           # both Running, RESTARTS 0: nobody notices
```

OpenShift (Kubernetes) only knows that the *process* is running. Whether the application is healthy, it cannot know
unless we tell it how to ask. That is what probes are for.

Delete the broken Pod; the Deployment immediately creates a fresh one: `oc delete pod <name>`.

---

## Step 6: liveness, readiness and startup probes

Our services implement the endpoints (see `app/*/app.py`):

| Endpoint | Returns 200 when | Returns an error when |
| --- | --- | --- |
| `/health/live` | the process works | only if switched off (`/admin/live/off`); **never** because of the database |
| `/health/ready` | startup delay over, schema created, database answers `SELECT 1` | any of these fails, or switched off |

Add the three probes to all three Deployments:

```bash
for s in catalog-service inventory-service order-service; do
  oc set probe deployment/$s --startup   --get-url=http://:8080/health/live  --period-seconds=2  --failure-threshold=30
  oc set probe deployment/$s --liveness  --get-url=http://:8080/health/live  --period-seconds=10 --failure-threshold=3 \
                                         --timeout-seconds=5
  oc set probe deployment/$s --readiness --get-url=http://:8080/health/ready --period-seconds=5  --failure-threshold=2 \
                                         --timeout-seconds=5
done
oc get deployment catalog-service -o yaml | grep -A8 Probe
```

The result in the Deployment is the same as if you had written it in the YAML (this is how `gke/*.yaml` does it):

```yaml
startupProbe:                              # up to 30 x 2 s to start; liveness waits until it succeeds
  httpGet: { path: /health/live, port: 8080 }
  periodSeconds: 2
  failureThreshold: 30
livenessProbe:                             # 3 failures in a row (about 30 s) -> container restarted
  httpGet: { path: /health/live, port: 8080 }
  periodSeconds: 10
  timeoutSeconds: 5                        # an answer slower than 5 s counts as a failure
  failureThreshold: 3
readinessProbe:                            # 2 failures in a row (about 10 s) -> Pod removed from the Service
  httpGet: { path: /health/ready, port: 8080 }
  periodSeconds: 5
  timeoutSeconds: 5
  failureThreshold: 2
```

> **Why `--timeout-seconds=5`?** The default probe timeout is **1 second**. Under heavy load (step 7) the probe request
> has to wait for a free thread behind the CPU-heavy orders; we measured 2–3 seconds with 0.5 CPU and 20 concurrent
> users. With a 1 s timeout OpenShift would declare the overloaded but perfectly working Pods dead and **restart them
> exactly when they are needed most**, a classic production incident. Probe timeouts must be chosen for the worst
> load, not for the idle system.

Every `oc set probe` changed the Pod template, so the Deployment rolled out new Pods (watch it in Topology).

### Experiment A: readiness takes a replica out of the load balancer

```bash
oc scale deployment/catalog-service --replicas=2
oc get pods -l app=catalog-service -w        # wait for 2 x 1/1, then Ctrl+C

curl -s -X POST $CATALOG/admin/ready/off     # note the pod name in the answer
oc get pods -l app=catalog-service -w        # after ~10 s that Pod shows 0/1 (not ready), but it is NOT restarted
```

```bash
oc describe service catalog-service | grep Endpoints      # only one IP left
for i in $(seq 8); do curl -s $CATALOG/; echo; done        # every answer comes from the other replica
```

Now switch it on again. The Route no longer sends anything to that Pod, so you have to reach it directly, through a
**port-forward** from your machine to the Pod:

```bash
oc port-forward pod/<name-of-the-unready-pod> 9090:8080 &
curl -s -X POST localhost:9090/admin/ready/on
kill %1                                      # stop the port-forward
oc get pods -l app=catalog-service           # 1/1 again, back in the Service
```

### Experiment B: liveness restarts a broken container

```bash
curl -s -X POST $CATALOG/admin/live/off
oc get pods -l app=catalog-service -w        # after ~30 s: RESTARTS 1 on that Pod
```

```bash
oc describe pod <name> | tail -15           # Events: "Liveness probe failed ... will be restarted"
```

After the restart the in-memory switch is reset, so the container is healthy again: a restart *repaired* it. This is
the kind of failure liveness probes are for (deadlock, corrupted in-memory state).

### Experiment C: zero-downtime rolling update with a slow start

Make the services "slow to start": readiness reports `warming up` for 30 seconds after the start. Keep requests running
in a second terminal while the Deployment rolls out the change:

```bash
# terminal 2: one request per second, prints only the status code and the replica
while true; do curl -s -o /dev/null -w '%{http_code} ' $CATALOG/products; sleep 1; done
```

```bash
# terminal 1
oc set env deployment/catalog-service STARTUP_DELAY_SECONDS=30
oc get pods -l app=catalog-service -w
```

The new Pods are `Running` but `0/1` for 30 seconds; the old Pods keep serving until the new ones are ready. Terminal 2
shows only `200`s. **Question 2.** What would happen without a readiness probe?

### Experiment D: the database goes down

```bash
oc scale deployment/postgres --replicas=0
oc get pods -w                               # after ~10 s all services: 0/1, but RESTARTS do not grow
curl -s -i $CATALOG/products                 # 503 from the router: "Application is not available"
oc scale deployment/postgres --replicas=1    # wait: everything becomes 1/1 again, without restarts
```

**Question 3.** If `/health/live` checked the database, what would have happened to the services during the outage?
**Question 4.** order-service's readiness checks only its own database, not catalog-service or inventory-service (see the
comment in `ready()` in `app/order-service/app.py`). Why?

Reset the experiments:

```bash
oc set env deployment/catalog-service STARTUP_DELAY_SECONDS-
oc scale deployment/catalog-service --replicas=1
```

---

## Step 7: automatic scaling with the HorizontalPodAutoscaler

### 7.1 Why order-service?

Every order runs the fake fraud check (`FRAUD_CHECK_ROUNDS=200000` rounds of SHA-256, see
`openshift/30-order-service.yaml`), so order-service uses a lot of CPU per request, while catalog-service and
inventory-service do almost nothing. Its container is limited to `500m` (half a CPU core) and requests `200m`.

```bash
curl -s $ORDER/fraud-check                   # "millis": the cost of one order on this cluster
oc adm top pods                              # current CPU (m = millicores) and memory of the Pods
```

### 7.2 Create the autoscaler

```bash
oc apply -f openshift/40-order-service-hpa.yaml
oc get hpa                                   # TARGETS: cpu: 2%/60%   MINPODS 1   MAXPODS 5
```

Read `openshift/40-order-service-hpa.yaml`:

* **target:** keep the average CPU usage of the Pods at **60% of their request** (60% of 200m = 120 millicores),
* the HPA computes `desired = ceil(current replicas × current usage / target)` and stays between `minReplicas: 1`
  and `maxReplicas: 5`,
* `behavior` slows it down for the demo: add at most **1 Pod every 30 s**, and remove Pods only after the load has been
  low for **60 s**, then 1 Pod every 30 s (the default scale-down wait is 5 minutes).

> The imperative short form would be `oc autoscale deployment/order-service --min=1 --max=5 --cpu-percent=60`. The HPA
> also appears in the console: **Administrator** → **Workloads** → **HorizontalPodAutoscalers**.

### 7.3 Watch

Open three more terminals (and the Topology view):

```bash
oc get hpa order-service -w                                   # terminal 2: usage and replica count
oc get pods -l app=order-service -w                           # terminal 3: Pods being created and deleted
while true; do clear; oc adm top pods; sleep 10; done         # terminal 4: CPU of every Pod
```

### 7.4 Load: JMeter

In terminal 1, from the `cloud_lab` folder (10 minutes, 20 users, reaching full load after 60 s):

```bash
jmeter -n -t jmeter/order-load.jmx \
  -Jhost=$(oc get route order-service -o jsonpath='{.spec.host}') -Jprotocol=https -Jport=443 \
  -Jthreads=20 -Jrampup=60 -Jduration=600 \
  -l openshift-run.jtl -e -o report-openshift
```

JMeter prints a `summary +` line every 30 seconds: throughput (`/s`) and average response time (`Avg`, ms).

What you should see (the numbers depend on the cluster):

| Time | What happens |
| --- | --- |
| 0–1 min | load ramps up; order-service CPU climbs to its 500m limit (≈ 250% of the request); response times grow |
| from ~1 min | `oc get hpa` shows e.g. `cpu: 248%/60%`; a new order-service Pod is added every 30 s: 2, 3, 4, 5 |
| each new Pod | starts, becomes **ready** (startup and readiness probes!), only then gets traffic; throughput steps up, response time drops |
| 5 replicas | `maxReplicas` reached; the HPA cannot do more (`ScalingLimited` in `oc describe hpa`) |
| after the test | CPU falls to ~0; after the 60 s stabilisation window one Pod is removed every 30 s, back to 1 |

During the run:

```bash
curl -s $ORDER/orders/stats                  # orders placed by each replica: all replicas take part
oc describe hpa order-service                # Events: "New size: 3; reason: cpu resource utilization above target"
```

### 7.5 Evaluate

Open `report-openshift/index.html` in a browser → **Charts**:

* **Over Time → Response Times Over Time:** response times rise at the start, then fall as Pods are added,
* **Throughput → Transactions Per Second:** throughput grows in steps, one step per new Pod.

**Question 5.** Why does `cpu` in `oc get hpa` go above 100%? (Hint: utilisation is measured against the *request*,
the container may use up to its *limit*.)
**Question 6.** Why does the HPA wait before removing Pods, but not before adding them?
**Question 7.** Can the database be scaled the same way? Why not?

### 7.6 Exercises

1. Run JMeter with `-Jthreads=5` and then with `-Jthreads=40`. How many replicas does the HPA settle on?
2. Change `averageUtilization` to `30` (`oc edit hpa order-service`) and repeat. What changes?
3. Create an HPA for catalog-service as well. Does it ever scale? Why not?
4. Set `FRAUD_CHECK_ROUNDS` to `50000` (`oc set env deployment/order-service FRAUD_CHECK_ROUNDS=50000`). What happens
   to the throughput of one Pod, and to the scaling?
5. While the test runs at 5 replicas, delete one order-service Pod (`oc delete pod ...`). What do JMeter and the HPA see?

> **If Pods stay `Pending`:** `oc describe pod <name>` probably says `exceeded quota`. The sandbox limits the total CPU
> and memory of your project (`oc get quota`). Lower `maxReplicas` or the requests/limits.

---

## Step 8: clean up

```bash
oc delete -f openshift/
oc delete bc,is catalog-service inventory-service order-service
oc get all                                   # should be (almost) empty
```

The sandbox deletes your project at the end of its 30 days anyway, but cleaning up frees the quota for the next lab.

---

## Summary

| Concept | Where you met it |
| --- | --- |
| BuildConfig, ImageStream, in-cluster build | step 2 |
| Deployment, Service, Route, Secret, PVC | steps 1, 3 |
| Service names as host names (service discovery) | step 3 |
| liveness vs. readiness vs. startup probe | steps 5, 6 |
| rolling update without downtime | step 6, experiment C |
| resource requests and limits | step 7 |
| HorizontalPodAutoscaler, scale-up/scale-down behaviour | step 7 |

Next: [Lab 3: the same on Google Cloud](lab3-gke.md).
