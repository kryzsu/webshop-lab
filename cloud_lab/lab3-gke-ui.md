# Lab 3 (web console version): the webshop on Google Cloud

This is the **browser-only** version of [Lab 3](lab3-gke.md): GKE Autopilot and Cloud Run are set up in the Google
Cloud console, the services are tried with their `/ui` web pages, and JMeter runs in its GUI. No `gcloud`, no `kubectl`.

**Goal:** run the webshop on **Google Kubernetes Engine (GKE) Autopilot**, plain Kubernetes without the OpenShift
extras, scale order-service with a HorizontalPodAutoscaler, and in the optional part run the CPU-heavy part on
**Cloud Run**, a serverless platform that scales by itself, even down to zero.

**Prerequisites:** [Lab 1](lab1-local.md); [Lab 2](lab2-openshift-ui.md) is recommended (the probes are explained
there). JMeter installed.

> The Google Cloud console changes often; menu names below may differ slightly. Every page can also be found by typing
> its name (e.g. "Artifact Registry") into the search bar at the top of the console.

---

## Costs: read this first

Google Cloud is **not free like the OpenShift sandbox**, but a lab run costs very little, and new accounts get free
trial credit:

* New Google Cloud accounts get a **free trial credit** (currently USD 300 for 90 days). A billing account (credit card)
  is needed, but you are not charged automatically when the trial ends.
* GKE's free tier credit covers the **cluster management fee** of one Autopilot cluster. You pay for the CPU/memory
  requested by your Pods, the load balancer and the disk: for this lab about **USD 0.10–0.30 per hour**.
* Cloud Run has a monthly free tier that this lab fits into.

**Delete everything at the end (step 9)**, otherwise the cluster keeps costing money. Current prices and free tier:
<https://cloud.google.com/free>.

---

## Step 0: project

1. Log in to <https://console.cloud.google.com>.
2. Project picker in the top bar → **New project** → name `webshop-lab` → **Create**, then select it in the picker.
3. **Billing**: make sure the project is linked to a billing account (or the free trial).
4. **APIs & Services** → **Enable APIs and services** → search and **Enable** each of: *Kubernetes Engine API*,
   *Artifact Registry API*, *Cloud Build API*, *Cloud Run Admin API*. (Most pages also offer an **Enable** button the
   first time you open them.)

---

## Step 1: container images

GKE runs images from a registry; unlike OpenShift, it does not build them from Git by itself. Choose one option.

### Option A: images prepared by the instructor (simplest)

Your instructor gives you three public image names, e.g.:

```text
docker.io/<instructor>/catalog-service:1.0
docker.io/<instructor>/inventory-service:1.0
docker.io/<instructor>/order-service:1.0
```

Skip to step 2.

> **For the instructor:** build the images once for both CPU architectures and push them to a public Docker Hub
> (or quay.io) repository, from the `cloud_lab/app` folder:
>
> ```bash
> docker login
> for s in catalog-service inventory-service order-service; do
>   docker buildx build --platform linux/amd64,linux/arm64 -t docker.io/<instructor>/$s:1.0 --push $s
> done
> ```

### Option B: build them yourself with Cloud Build, from GitHub

You need the code in a GitHub repository (see [Lab 2 web console, step 0.1](lab2-openshift-ui.md#01-put-the-code-on-github)).

1. **Artifact Registry** → **Repositories** → **Create repository**: name `webshop`, format **Docker**, mode
   **Standard**, location type **Region**, region `europe-west3` (or one near you) → **Create**.
   Open the repository and copy its path from the top of the page:
   `europe-west3-docker.pkg.dev/<project-id>/webshop`.
2. **Cloud Build** → **Triggers** → **Connect repository** → **GitHub (Cloud Build GitHub App)** → authenticate, select
   your repository → **Connect**.
3. **Create trigger**:
   * **Name:** `build-catalog-service`, **Region:** global or your region
   * **Event:** **Manual invocation**
   * **Source:** your repository, branch `main`
   * **Configuration:** **Dockerfile**; **Dockerfile directory:** `cloud_lab/app/catalog-service`;
     **Dockerfile name:** `Dockerfile`
   * **Image name:** `europe-west3-docker.pkg.dev/<project-id>/webshop/catalog-service:1.0`
   * **Create**
4. Create the same trigger for `inventory-service` and `order-service`.
5. Press **Run** next to each trigger. **Cloud Build** → **History** shows the builds and their logs. When they are
   green, the three images are in your Artifact Registry repository.

> If a build fails with a *permission denied* error: **IAM & Admin** → **IAM** → find the service account the trigger
> uses (shown in the trigger's settings) → **Edit** → add the roles **Artifact Registry Writer** and **Logs Writer**,
> then run the trigger again.

Below, `<image of catalog-service>` etc. means the image names of your option.

---

## Step 2: create a GKE Autopilot cluster

**Kubernetes Engine** → **Clusters** → **Create**. Choose **Autopilot** (the default):

* **Name:** `webshop`
* **Region:** `europe-west3` (the same as the registry)
* leave everything else on default → **Create**

Creating the cluster takes **5–10 minutes**. In **Autopilot** mode Google manages the nodes: you do not choose machine
types or node counts, the cluster adds and removes nodes based on what your Pods request.

---

## Step 3: deploy with the Deploy wizard

All four Deployments are created with **Kubernetes Engine** → **Workloads** → **Deploy**. The wizard has three parts:
the **container** (image and environment variables), the **configuration** (application name, namespace, cluster) and
the optional **Expose** part, which creates a Service.

> The wizard is made for quick starts: it typically creates **3 replicas** and attaches a **HorizontalPodAutoscaler**
> to every Deployment. After each deployment we fix this: one replica and no autoscaler (we add our own in step 6).

### 3.1 PostgreSQL

1. **Workloads** → **Deploy**.
2. **Container:** **Existing container image** → `quay.io/sclorg/postgresql-16-c9s`.
   **Environment variables** (**Add variable** for each):
   `POSTGRESQL_DATABASE` = `webshop`, `POSTGRESQL_USER` = `webshop`, `POSTGRESQL_PASSWORD` = `change-me-123`.
   **Done**.
3. **Configuration:** **Application name** `postgres`, **Namespace** `default`, **Cluster** `webshop`.
4. **Expose:** check **Expose deployment as a new service**: **Port** `5432`, **Target port** `5432`, protocol **TCP**,
   **Service type** **Cluster IP**. If the wizard shows a **Service name** field, set it to `postgres`.
5. **Deploy**.
6. When the Deployment page opens: if there is an **Autoscaler** section on **Details**, use **Actions** →
   **Autoscale** to delete/turn it off. Then **Actions** → **Scale** → **Edit replicas** → `1` → **Scale**.
7. **Gateways, Services & Ingress** (or **Services & Ingress**) → **Services**: note the name of the Service of
   postgres. If it is not `postgres`, use that name wherever this lab says `postgres`.

> **Simplifications compared with the command-line version:** the password is a plain environment variable instead of
> a Secret, and the database has **no persistent volume**: its data is lost when the Pod restarts. Both are fine for
> a lab, never for production (see `gke/00-postgres.yaml` for the proper version).

### 3.2 catalog-service and inventory-service

Deploy each with the wizard, then fix the replicas and the autoscaler as in 3.1, step 6:

| Field | catalog-service | inventory-service |
| --- | --- | --- |
| Container image | `<image of catalog-service>` (with Option B: **Select** → Artifact Registry) | `<image of inventory-service>` |
| Environment variables | `DB_HOST` = `postgres`, `DB_NAME` = `webshop`, `DB_USER` = `webshop`, `DB_PASSWORD` = `change-me-123` | the same |
| Application name | `catalog-service` | `inventory-service` |
| Expose | port `8080` → target port `8080`, **Cluster IP**, service name `catalog-service` | the same, `inventory-service` |

### 3.3 order-service

| Field | Value |
| --- | --- |
| Container image | `<image of order-service>` |
| Environment variables | the four `DB_...` variables as above, and<br>`CATALOG_URL` = `http://catalog-service:8080`<br>`INVENTORY_URL` = `http://inventory-service:8080`<br>`FRAUD_CHECK_ROUNDS` = `200000` |
| Application name | `order-service` |
| Expose | port `8080` → target port `8080`, **Service type: Load balancer**, service name `order-service` |

Fix the replicas and remove the wizard's autoscaler as before.

Only order-service gets a **Load balancer** Service: a public IP address from Google Cloud. catalog-service and
inventory-service are **Cluster IP** services, reachable only inside the cluster, as the book recommends. In OpenShift
the same role was played by Routes.

---

## Step 4: add probes and resource requests (YAML editor)

The wizard cannot set probes, so we edit the Deployment's YAML in the console.

For **each of the three services**: **Workloads** → click the Deployment → **YAML** tab → **Edit**. Find the container
(the lines under `containers:` → `- env: ...`, `image: ...`, `name: ...`) and add these keys **inside the container**,
at the same indentation as `image:`. If the container already has a `resources:` key, replace it.

```yaml
        resources:
          requests: { cpu: 250m, memory: 512Mi }    # Autopilot bills by request
        startupProbe:
          httpGet: { path: /health/live, port: 8080 }
          periodSeconds: 2
          failureThreshold: 30
        livenessProbe:
          httpGet: { path: /health/live, port: 8080 }
          periodSeconds: 10
          timeoutSeconds: 5
          failureThreshold: 3
        readinessProbe:
          httpGet: { path: /health/ready, port: 8080 }
          periodSeconds: 5
          timeoutSeconds: 5
          failureThreshold: 2
```

**Save**. The Deployment rolls out a new Pod. (What the probes do and why the timeout is 5 s is explained in
[Lab 2, step 6](lab2-openshift-ui.md#step-6-liveness-readiness-and-startup-probes).)

---

## Step 5: test

1. **Gateways, Services & Ingress** → **Services** → `order-service`: when its **Endpoints** column shows an address
   like `34.89.x.x:8080` (1–2 minutes), click it and append **`/ui`**: `http://34.89.x.x:8080/ui`.
2. On the page: **POST /orders**, product `99` (404), quantity `5000000` (409), **last 10 orders**,
   **GET /fraud-check** (the cost of the CPU-heavy part on this cluster).
3. **Workloads** → `order-service` → **Logs** tab: the access log of the requests. **Details** / **Overview**: CPU and
   memory charts of the Deployment.

catalog-service and inventory-service have no public address. That is intended: you reach them only through
order-service.

### Probes experiment (short)

1. **Workloads** → `order-service` → **Actions** → **Scale** → **Edit replicas** → `2`.
2. On the order-service `/ui` page: **readiness OFF**; note the Pod name.
3. **Workloads** → `order-service` → **Managed pods**: after ~10 s that Pod is *not ready* but keeps running.
   **Services** → `order-service` → the **Serving pods** list shows only the other Pod.
4. The GKE console has no terminal into a Pod, so to "repair" the unready Pod, delete it: click it → **Delete**. The
   Deployment starts a fresh Pod (readiness ON).
5. **liveness OFF**: after ~30 s the **Restarts** count of that Pod goes up; the Pod's **Events** tab shows
   `Liveness probe failed`.
6. Scale back to `1`.

> **Load balancing per connection.** The Google Cloud load balancer in front of a `LoadBalancer` Service distributes
> *connections*, not requests, and your browser reuses one connection. That is why **who answers?** often shows only
> one Pod here, while the OpenShift router (an HTTP proxy) spread single requests. JMeter opens many connections, so
> under load all Pods get work.

---

## Step 6: autoscaling with the HorizontalPodAutoscaler

**Workloads** → `order-service` → **Actions** → **Autoscale** → **Horizontal pod autoscaling**:

* **Minimum number of replicas** `1`, **Maximum number of replicas** `5`
* **Autoscaling metric:** **CPU**, target utilisation **60** %
* **Save**

This is the same HPA as on OpenShift, without the `behavior` section, so here Pods are removed only after the default
**5 minutes** of low load.

Prepare the views in separate browser tabs:

1. **Workloads** → `order-service` → **Details**: the **Autoscaler** section and the **Managed pods** list, and the CPU
   chart.
2. **Kubernetes Engine** → **Clusters** → `webshop` → **Nodes** tab: the number of nodes (new in this lab!).

### Load: JMeter in GUI mode

1. Start JMeter, **File** → **Open** → `cloud_lab/jmeter/order-load.jmx`.
2. **HTTP Request Defaults:** **Protocol** `http`, **Server Name or IP** the IP address of order-service (without
   `http://` and port), **Port Number** `8080`.
3. **Customers** (Thread Group): **Number of Threads** `20`, **Ramp-up period** `60`, **Duration** `600`.
4. Optional: **Summary Report** → **Write results to file** → `gke-run.jtl`.
5. Green **Start**. Watch **Summary Report** and **Response time graph**.

What you should see, and what is **different from OpenShift**:

* The HPA adds order-service Pods, as in Lab 2.
* Some new Pods stay **Pending** for a minute or two (the Pod's **Events**: no node has room for it), then Autopilot
  **adds a node** (Nodes tab). This is the second level of autoscaling: the **HPA scales Pods**, the **cluster
  autoscaler scales nodes**. In the OpenShift sandbox the shared cluster was large enough, and you could not see its
  nodes.
* After **Stop**, the HPA removes the extra Pods after about 5 minutes, and later Autopilot removes the nodes that are
  no longer needed.

If you saved the results: **Tools** → **Generate HTML report** → open `index.html` → **Charts** → *Response Times Over
Time* and *Transactions Per Second*. Compare them with the OpenShift report: where does the slower node provisioning
show up?

**Question 1.** With Autopilot you pay for the *requests* of the running Pods. What does that mean for the cost of
`maxReplicas: 5` vs. `maxReplicas: 50`?
**Question 2.** Why does it make sense that a Pod waits in `Pending` instead of being started on an overloaded node?

---

## Step 7 (optional, part B): serverless with Cloud Run

Cloud Run runs a container image without any cluster: you give it an image, it gives you an https URL. It scales by
the number of **concurrent requests** per instance (not by CPU), and it scales down to **zero** when there is no traffic.
There is no database here, so we use only the database-free part of order-service, `/fraud-check`.

**Cloud Run** → **Deploy container** (or **Create service**):

1. **Container image URL:** `<image of order-service>` (with Option B: **Select** → Artifact Registry).
2. **Service name:** `fraud-check`; **Region:** your region.
3. **Authentication:** **Allow unauthenticated invocations** (public).
4. **Service scaling / Autoscaling:** **minimum instances** `0`, **maximum instances** `10`.
5. Open **Containers, volumes, networking, security** (container settings):
   * **Container port:** `8080`
   * **Memory** `512 MiB`, **CPU** `1`
   * **Maximum concurrent requests per instance:** `4`
   * **Variables & Secrets** → **Add variable:** `FRAUD_CHECK_ROUNDS` = `200000`
6. **Create**. After a minute the service page shows its **URL**.

Open `<URL>/ui` and press **GET /fraud-check**. (The readiness buttons show that the database is missing: Cloud Run does
not use our readiness endpoint, it only checks that the port is open.)

`Maximum concurrent requests per instance: 4` means: at most 4 requests at the same time per instance; when more arrive,
Cloud Run starts more instances, **within seconds**.

**Load:** in JMeter set **HTTP Request Defaults** → **Protocol** `https`, **Server Name** the host of the Cloud Run URL
(e.g. `fraud-check-xxxxxxxx.europe-west3.run.app`), **Port** `443`. Click the **POST order-service** sampler and change
its **Path** to `/fraud-check`. **Customers:** 20 threads, ramp-up 30, duration 180. **Start**.

Watch **Cloud Run** → `fraud-check` → **Metrics** → **Container instance count**. After the test the number of instances
drops back to **0**; the first request after some idle minutes has a **cold start** (open `<URL>/fraud-check` in the
browser and compare its time with the next request, e.g. in the browser's developer tools → Network).

| | HPA on OpenShift / GKE | Cloud Run |
| --- | --- | --- |
| scales by | CPU (or memory, custom metrics) | concurrent requests per instance |
| reaction time | 30 s – minutes (metrics, stabilisation, maybe new nodes) | seconds |
| minimum | `minReplicas` ≥ 1 (always paying) | 0 (cold start on the first request) |
| you manage | Deployments, Services, probes, HPA, (cluster) | one form |
| good for | long-running services, databases next to them, full control | stateless HTTP services, spiky traffic |

**Question 3.** Why would you *not* move the PostgreSQL database to Cloud Run?

---

## Step 8: exercises

1. Cloud Run → `fraud-check` → **Edit & deploy new revision** → set **Maximum concurrent requests per instance** to `1`
   and repeat the load. How many instances start?
2. Set the minimum replicas of the order-service autoscaler to `2`. What do you gain, and what does it cost?
3. Look at **SQL** (Cloud SQL) in the console, but do not create an instance (it costs more). Which environment
   variables of the services would change if the database moved there?

---

## Step 9: clean up (important: the cluster costs money)

1. **Cloud Run** → select `fraud-check` → **Delete**.
2. **Kubernetes Engine** → **Clusters** → select `webshop` → **Delete** (this also deletes its load balancer).
3. Option B only: **Artifact Registry** → select `webshop` → **Delete**; **Cloud Build** → **Triggers** → delete the
   triggers.

Or delete the whole project: **IAM & Admin** → **Settings** → **Shut down**. Check **Billing** → **Reports** the next
day.

---

## Summary

| Concept | OpenShift console (Lab 2) | Google Cloud console (Lab 3) |
| --- | --- | --- |
| image build | Import from Git (BuildConfig + ImageStream in the cluster) | Cloud Build trigger → Artifact Registry |
| deploying | Import from Git / Import YAML | Workloads → Deploy wizard, then YAML editor |
| publishing a service | Route (https) | Service of type Load balancer (public IP) |
| probes | Add Health Checks form | YAML editor |
| HPA | Add HorizontalPodAutoscaler | Actions → Autoscale |
| node scaling | not visible (shared sandbox) | Autopilot adds and removes nodes (Nodes tab) |
| serverless alternative | (OpenShift Serverless) | Cloud Run |

The same lab with `gcloud` and `kubectl`: [lab3-gke.md](lab3-gke.md).
