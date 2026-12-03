# Lab 2 (web console version): the webshop on OpenShift

This is the **browser-only** version of [Lab 2](lab2-openshift.md): the same steps, but everything is done in the
OpenShift web console, the services are tried with their `/ui` web pages, and JMeter runs in its GUI. No `oc`, no `curl`.

**Goal:** build the three services from Git inside OpenShift, deploy them with a PostgreSQL database, add liveness and
readiness probes and watch what they do, and let the **HorizontalPodAutoscaler** scale order-service up and down under a
JMeter load test.

**Prerequisites:** [Lab 1](lab1-local.md) (you know the services), a **GitHub account**, JMeter installed.

> **Console versions.** The menu names below are those of the console's **Developer** perspective (*+Add*, *Topology*,
> *Observe*, …), switched with the selector at the top of the left menu. In newer consoles (OpenShift 4.19+) that have no
> perspective selector, the same pages are in the single left menu. Labels can differ slightly between versions.

---

## Step 0: preparations

### 0.1 Put the code on GitHub

OpenShift builds the images from a Git repository, so the code must be in a **public** repository.

1. On GitHub: **New repository**, e.g. `webshop-lab`, **Public**, then **Create repository**.
2. **uploading an existing file** → drag the whole `cloud_lab` folder into the page → **Commit changes**.
3. Check that the file `cloud_lab/app/catalog-service/Dockerfile` is visible in the repository.

Below, `https://github.com/<you>/webshop-lab` is your repository, and the code is in the `/cloud_lab/app/...` folders
(if you uploaded the *contents* of `cloud_lab`, the folders are `/app/...`).

### 0.2 Get a free OpenShift cluster

1. Go to <https://sandbox.redhat.com>, log in with (or create) a free Red Hat account and start the
   **Developer Sandbox**. On the first start you verify your phone number with an SMS code.
2. Launch **OpenShift**. You own one project called `<username>-dev`; check that it is selected in the **Project**
   drop-down at the top of the pages.
3. Open **Topology** (left menu). Keep this view open during the whole lab: it shows every component and its Pods.

---

## Step 1: the database (Import YAML)

1. Click the **+** icon in the top bar (**Import YAML**).
2. Open `cloud_lab/openshift/00-postgres.yaml` in a text editor, copy the whole content and paste it into the editor.
3. Click **Create**. The console lists the four created objects: Secret, PersistentVolumeClaim, Deployment, Service.

In **Topology** a `postgres` component appears inside an application group called **webshop** (the label
`app.kubernetes.io/part-of: webshop` puts it there). Wait until its ring turns dark blue (Pod running).

Look at what you created:

* Click the `postgres` circle → side panel → **Resources**: the Pod, the Service `postgres` (the host name the services
  will use).
* **Secrets** (left menu, or Administrator → Workloads → Secrets) → `webshop-db` → **Reveal values**: the credentials.
* Click the Pod → **Terminal** tab: a shell *inside* the container. Type `psql -d webshop -c '\l'`.

---

## Step 2: build and deploy catalog-service from Git

1. **+Add** → **Import from Git**.
2. **Git Repo URL:** `https://github.com/<you>/webshop-lab`. Click **Show advanced Git options** and set
   **Context dir** to `/cloud_lab/app/catalog-service`.
3. **Import Strategy:** the console detects the Dockerfile; check that **Dockerfile** is selected and
   **Dockerfile path** is `Dockerfile`.
4. **General:** **Application** = `webshop`, **Name** = `catalog-service`.
5. **Resource type:** **Deployment**.
6. **Advanced options:**
   * **Target port:** `8080`.
   * **Create a route** checked. Open **Show advanced Routing options**, check **Secure Route**, **TLS termination** =
     `Edge`, **Insecure traffic** = `Redirect`.
   * Click **Resource limits** (in the "Click on the names to access advanced options" line):
     CPU **request** `200` millicores, **limit** `500` millicores; memory **request** `128` MiB, **limit** `256` MiB.
   * **Health checks:** leave empty for now (step 6).
7. Click **Create**.

In **Topology** the new component shows a build icon. Click it → side panel → **Resources** → **Builds** →
**View logs**: OpenShift clones your repository and runs the Docker build. When the build finishes, the image is
pushed into the cluster's own registry (an **ImageStream**) and the Deployment starts the Pod.

### Connect it to the database

The Pod is running, but it does not know where the database is. Click the `catalog-service` circle → **Actions** (or
right click) → **Edit Deployment**, or go to the Deployment page → **Environment** tab:

1. Under **Single values (env)** add `DB_HOST` = `postgres`.
2. Under **All values from existing ConfigMaps or Secrets (envFrom)** select the Secret **webshop-db**
   (it supplies `DB_NAME`, `DB_USER` and `DB_PASSWORD`).
3. **Save**. Changing the environment changes the Pod template, so a new Pod is rolled out (watch the ring).

### Spread every request over the replicas

By default the OpenShift router sets a cookie that keeps a browser on the same Pod. For the experiments we want
every request to be balanced:

**Administrator** perspective → **Networking** → **Routes** → `catalog-service` → **Actions** → **Edit annotations** →
add the two annotations below → **Save**:

| Key | Value |
| --- | --- |
| `haproxy.router.openshift.io/disable_cookies` | `true` |
| `haproxy.router.openshift.io/balance` | `roundrobin` |

---

## Step 3: inventory-service and order-service

Repeat step 2 for the two other services:

| | inventory-service | order-service |
| --- | --- | --- |
| Context dir | `/cloud_lab/app/inventory-service` | `/cloud_lab/app/order-service` |
| Name | `inventory-service` | `order-service` |
| Create a route | not needed (internal service) | **yes**, secure, edge, redirect |
| Resource limits | as for catalog-service | as for catalog-service |
| Environment: single values | `DB_HOST` = `postgres` | `DB_HOST` = `postgres`<br>`CATALOG_URL` = `http://catalog-service:8080`<br>`INVENTORY_URL` = `http://inventory-service:8080`<br>`FRAUD_CHECK_ROUNDS` = `200000` |
| Environment: envFrom | Secret `webshop-db` | Secret `webshop-db` |
| Route annotations | – | the same two as for catalog-service |

Notice that order-service reaches the others by their **Service name** (`http://catalog-service:8080`), not by an IP
address: this is service discovery in Kubernetes.

When all builds are done, Topology shows four components in the `webshop` group. Click one and look at
**Resources**: BuildConfig, Build, Pod, Service, Route. Also look at **Builds** and **Project** → **Inventory** in the
left menu.

---

## Step 4: test the system in the browser

In **Topology** every component with a Route has a small **Open URL** arrow icon at its top right corner. Click the one
on **order-service**; a new tab opens with the service's address. Append **`/ui`** to the address.

On the **order-service /ui** page:

1. **POST /orders** with the default values: the answer is the new order (HTTP 201), with the product name and price
   copied from catalog-service and a reservation id from inventory-service.
2. Product `99` → 404; quantity `5000000` → 409 (out of stock).
3. **last 10 orders**, **orders per pod**.
4. **GET /fraud-check**: `millis` is the cost of the CPU-heavy part of one order on this cluster.

Open **catalog-service** the same way (`/ui`): list the products, create a new one.

Look at the logs and the database:

* Topology → `order-service` → **Resources** → Pod → **View logs**: every request appears in the access log.
* `postgres` Pod → **Terminal**:
  `psql -d webshop -c 'select id, product_name, served_by from ordering.orders'`.

**Question 1.** inventory-service has no Route. How can order-service still use it? Who can reach inventory-service?

---

## Step 5: life without probes

1. Topology → click `catalog-service` → **Details** tab of the side panel: press the **up arrow** next to the Pod ring
   to scale to **2** Pods.
2. On the catalog-service `/ui` page press **who answers? (10 requests)**: both Pods answer.
3. Press **liveness OFF**. The answer shows which Pod was switched off. Press **GET /health/live** a few times: the
   switched-off Pod answers `500`.
4. Topology / Pod list: both Pods are **Running**, **0 restarts**. Nobody notices.

OpenShift only knows that the *process* is running. Whether the application is healthy, it cannot know unless we tell
it how to ask: that is what probes are for.

Delete the broken Pod: side panel → **Resources** → click the Pod → **Actions** → **Delete Pod**. The Deployment
immediately creates a new one.

---

## Step 6: liveness, readiness and startup probes

Our services implement the endpoints (see `app/*/app.py`):

| Endpoint | Returns 200 when | Returns an error when |
| --- | --- | --- |
| `/health/live` | the process works | only if switched off (`liveness OFF`); **never** because of the database |
| `/health/ready` | startup delay over, schema created, database answers `SELECT 1` | any of these fails, or switched off |

For **each of the three services**: Topology → right click the component → **Add Health Checks**. Add all three
probes; after filling in a probe, click the **✓** (check mark) next to it, finally click **Add**:

| | Readiness probe | Liveness probe | Startup probe |
| --- | --- | --- | --- |
| Type | HTTP GET | HTTP GET | HTTP GET |
| Path | `/health/ready` | `/health/live` | `/health/live` |
| Port | `8080` | `8080` | `8080` |
| Failure threshold | `2` | `3` | `30` |
| Period (seconds) | `5` | `10` | `2` |
| Timeout (seconds) | `5` | `5` | `1` |

* **Startup:** up to 30 × 2 s to start; the other probes wait until it succeeds.
* **Liveness:** 3 failures in a row (about 30 s) → the container is **restarted**.
* **Readiness:** 2 failures in a row (about 10 s) → the Pod is **removed from the Service** (gets no traffic), but keeps
  running.

> **Why a 5-second timeout?** The default is **1 second**. Under heavy load (step 7) the probe request has to wait for
> a free thread behind the CPU-heavy orders; we measured 2–3 seconds with 0.5 CPU and 20 concurrent users. With a 1 s
> timeout OpenShift would declare the overloaded but working Pods dead and **restart them exactly when they are needed
> most**, a classic production incident.

Adding the probes changed the Pod template, so every Deployment rolled out new Pods. Open a Deployment → **YAML** tab
and find `readinessProbe`, `livenessProbe` and `startupProbe`: the form wrote the same YAML that `gke/*.yaml` contains.

### Experiment A: readiness takes a replica out of the load balancer

1. Make sure catalog-service has **2** Pods (up arrow).
2. catalog-service `/ui` → **readiness OFF**; note the Pod name in the answer.
3. After ~10 s, the Pod list (Topology → Resources, or Deployment → **Pods** tab) shows that Pod as **Running** but
   **not ready (0/1)**. It is *not* restarted.
4. **Administrator** → **Networking** → **Services** → `catalog-service` → **Pods** tab: only the ready Pod receives
   traffic.
5. **who answers?** on the `/ui` page: every answer now comes from the other Pod.

Now switch it on again. The Route sends nothing to that Pod any more, so the button on the page cannot reach it. Open
the unready Pod → **Terminal** tab and call the service from inside the container:

```bash
python -c "import urllib.request as u; print(u.urlopen(u.Request('http://localhost:8080/admin/ready/on', method='POST')).read())"
```

After a few seconds the Pod is ready (1/1) and back in the Service. (Deleting the Pod would also help: the new Pod
starts with readiness ON.)

### Experiment B: liveness restarts a broken container

1. catalog-service `/ui` → **liveness OFF**; note the Pod name.
2. Watch the Pod list: after ~30 s the **Restarts** column of that Pod becomes **1**.
3. Open the Pod → **Events** tab: `Liveness probe failed: HTTP probe failed with statuscode: 500`,
   `Container catalog-service failed liveness probe, will be restarted`.

After the restart the in-memory switch is reset, so the container is healthy again: the restart *repaired* it.

### Experiment C: zero-downtime rolling update with a slow start

1. catalog-service Deployment → **Environment** tab → add `STARTUP_DELAY_SECONDS` = `30` → **Save**.
   For 30 seconds after the start, readiness answers `warming up`.
2. Immediately go to the catalog-service `/ui` page and keep pressing **GET /products** (or **who answers?**).
3. In Topology the ring shows new Pods starting next to the old ones. The new Pods are *Running* but *not ready* for
   30 seconds; the old Pods keep serving until the new ones are ready. Your requests never fail.

**Question 2.** What would the users see during the update without a readiness probe?

### Experiment D: the database goes down

1. Topology → `postgres` → **Details** → **down arrow** to **0** Pods.
2. After ~10 s all three services are *not ready*; their **Restarts** stay 0.
3. Open the catalog-service `/ui` page (reload): the router answers **"Application is not available"**, because the
   Route has no ready Pod behind it.
4. Scale `postgres` back to **1**. The services become ready again by themselves, without restarts.

**Question 3.** If `/health/live` checked the database, what would have happened to the services during the outage?
**Question 4.** order-service's readiness checks only its own database, not catalog-service or inventory-service. Why?

**Reset:** remove `STARTUP_DELAY_SECONDS` from catalog-service's Environment (the **–** icon next to it, **Save**) and
scale catalog-service back to **1** Pod.

---

## Step 7: automatic scaling with the HorizontalPodAutoscaler

### 7.1 Why order-service?

Every order runs the fake fraud check (`FRAUD_CHECK_ROUNDS` = 200 000 rounds of SHA-256), so order-service uses a lot of
CPU per request, while catalog-service and inventory-service do almost nothing. Its container may use at most `500m`
(half a CPU core) and requests `200m`.

### 7.2 Create the autoscaler

Topology → right click `order-service` → **Add HorizontalPodAutoscaler**.

1. **Form view:** **Name** `order-service`, **Minimum Pods** `1`, **Maximum Pods** `5`, **CPU Utilization** `60` %.
2. Switch to **YAML view** and add the `behavior` section at the end of `spec` (same indentation as `metrics`). It
   slows the scaling down so that every step can be followed:

```yaml
     behavior:
       scaleUp:
         stabilizationWindowSeconds: 0
         policies:
           - type: Pods
             value: 1
             periodSeconds: 30
       scaleDown:
         stabilizationWindowSeconds: 60
         policies:
           - type: Pods
             value: 1
             periodSeconds: 30
```

3. **Save**.

What it means:

* **target:** keep the average CPU usage of the Pods at **60 % of their request** (60 % of 200m = 120 millicores),
* the HPA computes `desired = ceil(current replicas × current usage / target)` and stays between 1 and 5,
* `behavior`: add at most **1 Pod every 30 s**; remove Pods only after the load has been low for **60 s**, then 1 Pod
  every 30 s (the default waiting time before scaling down is 5 minutes).

### 7.3 Prepare the views

Open these in separate browser tabs:

1. **Topology**, `order-service` selected: the ring shows the number of Pods.
2. **Administrator** → **Workloads** → **HorizontalPodAutoscalers** → `order-service`: current and desired replicas,
   current CPU utilisation, and the conditions/events of the HPA.
3. **Observe** → **Dashboard** (Developer perspective), or Administrator → **Observe** → **Dashboards** →
   *Kubernetes / Compute Resources / Namespace (Pods)*: CPU usage per Pod.
4. order-service Deployment → **Pods** tab.

### 7.4 Load: JMeter in GUI mode

1. Start JMeter (`jmeter` from a terminal, or `bin/jmeter.bat` on Windows) and **File** → **Open** →
   `cloud_lab/jmeter/order-load.jmx`.
2. Click **HTTP Request Defaults** in the tree and overwrite the property expressions with real values:
   * **Protocol:** `https`
   * **Server Name or IP:** the host of the order-service Route, without `https://` and without a path, e.g.
     `order-service-<username>-dev.apps.sandbox-xx.xxxx.p1.openshiftapps.com`
   * **Port Number:** `443`
3. Click **Customers** (the Thread Group): **Number of Threads** `20`, **Ramp-up period** `60`, **Duration** `600`.
4. Optional, for an HTML report later: click **Summary Report** and enter a file name, e.g. `openshift-run.jtl`, in
   **Write results to file**.
5. Press the green **Start** button. Watch **Summary Report** (throughput, average response time, error %) and
   **Response time graph**.

> JMeter's GUI is fine for 20 users. For real load tests JMeter is run without the GUI, as in the command-line version
> of this lab.

What you should see (the numbers depend on the cluster):

| Time | What happens |
| --- | --- |
| 0–1 min | load ramps up; order-service CPU climbs to its 500m limit (≈ 250 % of the request); response times grow |
| from ~1 min | the HPA page shows e.g. `248 % / 60 %`; a new Pod is added every 30 s: 2, 3, 4, 5 (watch the ring) |
| each new Pod | starts, becomes **ready** (startup and readiness probes!), only then gets traffic; throughput rises, response time falls |
| 5 replicas | `maxReplicas` reached; the HPA cannot do more (`ScalingLimited` condition on the HPA page) |
| after the test (press the red **Stop**) | CPU falls to ~0; after 60 s one Pod is removed every 30 s, back to 1 |

During the run press **orders per pod** on the order-service `/ui` page: every replica places orders.

### 7.5 Evaluate

* The **Events** of the HPA: `New size: 3; reason: cpu resource utilization (percentage of request) above target`.
* If you saved the results to a file: **Tools** → **Generate HTML report**, select the `.jtl` file and an empty output
  folder, **Generate report**, then open `index.html` → **Charts** → *Response Times Over Time* and
  *Transactions Per Second*: response times fall and the throughput rises in steps, one step per new Pod.

**Question 5.** Why can the CPU utilisation on the HPA page go above 100 %? (Hint: utilisation is measured against the
*request*; the container may use up to its *limit*.)
**Question 6.** Why does the HPA wait before removing Pods, but not before adding them?
**Question 7.** Can the database be scaled the same way? Why not?

### 7.6 Exercises

1. Run JMeter with 5 and then with 40 threads. How many replicas does the HPA settle on?
2. Change the target to 30 % (HPA page → **Actions** → **Edit HorizontalPodAutoscaler**) and repeat.
3. Add an HPA to catalog-service as well. Does it ever scale? Why not?
4. Set `FRAUD_CHECK_ROUNDS` to `50000` in order-service's Environment. What happens to the throughput of one Pod and to
   the scaling?
5. While the test runs at 5 replicas, delete one order-service Pod. What do JMeter and the HPA see?

> **If Pods stay `Pending`:** the Pod's **Events** probably say `exceeded quota`. The sandbox limits the total CPU and
> memory of your project (**Administrator** → **Administration** → **ResourceQuotas**). Lower the maximum Pods or the
> resource limits.

---

## Step 8: clean up

1. **Topology** → right click the **webshop** application group (the dashed box around the components) →
   **Delete application** → type `webshop` → **Delete**. This deletes the Deployments, Services, Routes, BuildConfigs
   and ImageStreams of the group.
2. Check **Administrator** → **Storage** → **PersistentVolumeClaims** (`postgres-data`), **Workloads** → **Secrets**
   (`webshop-db`) and **HorizontalPodAutoscalers**, and delete what is left (**⋮** → **Delete**).

---

## Troubleshooting

The most common problems of this lab, with the message you see and the fix.

### Import from Git: `dockerfilePath must be a relative path within your source location`

The folder path was typed into **Dockerfile path** instead of **Context dir**. The two fields are separate:

| Field | Where | Value |
| --- | --- | --- |
| **Context dir** | **Show advanced Git options**, under the Git Repo URL | `/cloud_lab/app/catalog-service` |
| **Dockerfile path** | appears after selecting the **Dockerfile** strategy | `Dockerfile` (file name only, relative to Context dir) |

The console re-detects the import strategy whenever the URL or the Context dir changes, and this can reset fields you
already filled in. Fill in the form in this order: Git Repo URL → Context dir → wait until the box says
**Dockerfile detected** (not *Builder Image detected*) → check Dockerfile path → the rest. Before **Create**, open the
advanced Git options once more and check that Context dir is still set.

### Build fails: `COPY requirements.txt .` … `no such file or directory`

The Dockerfile was found, but the build ran from the **repository root**, so the Context dir was not saved. No need to
re-import: **Builds** → **BuildConfigs** → the service → **YAML** tab, set

```yaml
  source:
    type: Git
    git:
      uri: https://github.com/<you>/webshop-lab.git
    contextDir: cloud_lab/app/catalog-service
  strategy:
    type: Docker
    dockerStrategy:
      dockerfilePath: Dockerfile
```

then **Save** and **Actions** → **Start build**.

### Service log: `password authentication failed for user "webshop"`

The service reaches the database (`DB_HOST` is right) but the Secret `webshop-db` is not attached. Without
`DB_PASSWORD` the code falls back to its local default `webshop`, while the database was created with the password of
the Secret. Fix: Deployment → **Environment** → **All values from existing ConfigMaps or Secrets (envFrom)** → add
**webshop-db** → **Save**. Do it for all three services.

If it still fails: the PostgreSQL image sets the password only when it initialises an **empty** volume. If the Secret
was changed after the first start, change it back, or delete the `postgres` Deployment **and** the `postgres-data` PVC
and import `00-postgres.yaml` again (all data is lost).

### `504 Gateway Time-out` on a request

The OpenShift router waits **30 seconds** for an answer. A request that computes longer, e.g. `/fraud-check` with
`rounds=200000000` instead of `200000`, is cut off by the router (the Pod may keep computing). Keep the rounds at the
lab value; one call should take well under a second.

### The HPA does not add Pods

* **Administrator** → **Workloads** → **HorizontalPodAutoscalers** is **empty**: the HPA was never created. A CPU peak
  in the metrics does not scale anything by itself. Create it as in step 7.2, or import `openshift/40-order-service-hpa.yaml`.
* The HPA shows `<unknown> / 60%`: order-service has **no CPU request**, so the utilisation cannot be computed.
  Set the resource limits of step 2 (request 200m, limit 500m). Hint: if the CPU chart of the Pod goes above `0.5`,
  the limit of 500m is not set.
* Only one long request is running: the HPA scales out for **many concurrent** requests. One request runs on one thread
  of one Pod and cannot be split. Use JMeter (step 7.4) with 20 users.

---

## Summary

| Concept | Where you met it in the console |
| --- | --- |
| Import YAML | step 1 |
| Import from Git: BuildConfig, Build, ImageStream, Deployment, Service, Route | steps 2, 3 |
| Environment variables, Secret as `envFrom` | steps 2, 3 |
| Service names as host names (service discovery) | step 3 |
| Pod logs, Pod terminal, Events | steps 1, 4, 6 |
| Add Health Checks: liveness, readiness, startup probe | step 6 |
| rolling update without downtime | step 6, experiment C |
| resource requests and limits | steps 2, 7 |
| HorizontalPodAutoscaler | step 7 |
| typical errors and their fixes | Troubleshooting |

The same lab with `oc`: [lab2-openshift.md](lab2-openshift.md). Next: [Lab 3 (web console version)](lab3-gke-ui.md).
