# Lab 3: the webshop on Google Cloud (GKE Autopilot and Cloud Run)

**Goal:** run the same images on **Google Kubernetes Engine (GKE) Autopilot**, plain Kubernetes without the OpenShift
extras, and scale order-service with the same HorizontalPodAutoscaler. In the optional part B the CPU-heavy part runs on
**Cloud Run**, a serverless platform that scales by itself, even down to zero.

**Prerequisites:** [Lab 1](lab1-local.md). Lab 2 is recommended (the probe experiments are explained there), but not
required. JMeter on your own machine.

---

## Costs: read this first

Google Cloud is **not free like the OpenShift sandbox**, but a lab run costs very little, and new accounts get free
trial credit:

* New Google Cloud accounts get a **free trial credit** (currently USD 300 for 90 days). A billing account (credit card)
  is needed, but you are not charged automatically when the trial ends.
* GKE's free tier credit covers the **cluster management fee** of one Autopilot cluster. You pay for the CPU/memory
  requested by your Pods, the load balancer and the disk: for this lab about **USD 0.10–0.30 per hour**.
* Cloud Run has a monthly free tier that this lab fits into.

**Delete everything at the end (step 9)**, otherwise the cluster keeps costing money. Check the current prices and free
tier on <https://cloud.google.com/free>.

---

## Step 0: project and Cloud Shell

1. Log in to <https://console.cloud.google.com> and create a new project, e.g. `webshop-lab` (top bar → project picker →
   **New project**). Make sure a billing account (or the free trial) is linked to it.
2. Open **Cloud Shell** (the `>_` icon top right). It is a free Linux VM in the browser with `gcloud`, `kubectl`,
   `docker` and `git` preinstalled, so you install nothing.
3. Get the lab files into Cloud Shell: `git clone <your repository>`, or zip the `cloud_lab` folder and use
   Cloud Shell's **⋮ → Upload**. Then `cd cloud_lab`.

Set some variables (repeat this whenever you open a new Cloud Shell session):

```bash
export PROJECT_ID=$(gcloud config get-value project)
export REGION=europe-west3                                  # Frankfurt; any region close to you works
export REGISTRY=$REGION-docker.pkg.dev/$PROJECT_ID/webshop
echo $PROJECT_ID $REGISTRY
```

Enable the APIs this lab uses (once per project, takes a minute):

```bash
gcloud services enable container.googleapis.com artifactregistry.googleapis.com run.googleapis.com
```

---

## Step 1: build the images and push them to Artifact Registry

OpenShift had a built-in registry (ImageStreams). On Google Cloud the images go into **Artifact Registry**:

```bash
gcloud artifacts repositories create webshop --repository-format=docker --location=$REGION
gcloud auth configure-docker $REGION-docker.pkg.dev        # lets docker push there

for s in catalog-service inventory-service order-service; do
  docker build -t $REGISTRY/$s:1.0 app/$s && docker push $REGISTRY/$s:1.0
done

gcloud artifacts docker images list $REGISTRY
```

> Cloud Shell is an `amd64` machine, like the cluster nodes. If you build on an Apple Silicon Mac instead, use
> `docker buildx build --platform linux/amd64 -t ... --push app/$s`.

---

## Step 2: create a GKE Autopilot cluster

In **Autopilot** mode Google manages the nodes: you do not choose machine types or node counts, the cluster adds and
removes nodes based on what your Pods request.

```bash
gcloud container clusters create-auto webshop --region=$REGION        # takes about 5-10 minutes
gcloud container clusters get-credentials webshop --region=$REGION    # configures kubectl
kubectl get nodes
```

Create a namespace for the lab and make it the default (on OpenShift the sandbox did this for you):

```bash
kubectl create namespace webshop
kubectl config set-context --current --namespace=webshop
```

---

## Step 3: deploy the database and the services

```bash
kubectl apply -f gke/00-postgres.yaml
kubectl get pods -w                          # wait for postgres 1/1 Running (Autopilot may first add a node)

for f in gke/10-catalog-service.yaml gke/20-inventory-service.yaml gke/30-order-service.yaml; do
  envsubst < $f | kubectl apply -f -          # envsubst puts the value of $REGISTRY into the image names
done
kubectl get pods -w
```

Compare `gke/30-order-service.yaml` with `openshift/30-order-service.yaml`:

| | OpenShift (Lab 2) | GKE (this lab) |
| --- | --- | --- |
| image | built in the cluster, ImageStream `order-service:latest` | built in Cloud Shell, Artifact Registry `$REGISTRY/order-service:1.0` |
| public access | **Route** (https, host name from the cluster) | **Service `type: LoadBalancer`** (a public IP address from Google Cloud) |
| probes | added later with `oc set probe` | already in the manifest |
| resources | request 200m, limit 500m | request 250m; Autopilot may set the limit equal to the request |
| Postgres volume permissions | OpenShift sets them automatically | `securityContext.fsGroup: 26` in `gke/00-postgres.yaml` |
| user ID | random UID | the `USER` of the image (1001) |

Wait for the public IP address of order-service (1–2 minutes):

```bash
kubectl get service order-service -w         # EXTERNAL-IP changes from <pending> to an address; Ctrl+C
export ORDER_IP=$(kubectl get service order-service -o jsonpath='{.status.loadBalancer.ingress[0].ip}')
export ORDER=http://$ORDER_IP:8080
```

Only order-service is public. catalog-service and inventory-service are `ClusterIP` services: reachable only inside the
cluster, exactly as the book recommends.

---

## Step 4: test

```bash
curl -s $ORDER/
curl -s -X POST $ORDER/orders -H 'Content-Type: application/json' -d '{"customerId": 1, "productId": 2, "quantity": 3}'
curl -s $ORDER/orders
curl -s $ORDER/fraud-check
```

To reach an internal service from Cloud Shell, use a port-forward:

```bash
kubectl port-forward service/catalog-service 8081:8080 &
curl -s localhost:8081/products
kill %1
```

Look at the logs and the database:

```bash
kubectl logs deploy/order-service
kubectl exec deploy/postgres -- psql -d webshop -c 'select id, product_name, served_by from ordering.orders'
```

In the Cloud Console: **Kubernetes Engine → Workloads** shows the Deployments, their Pods, logs and CPU/memory charts.

---

## Step 5: probes (short version)

The probes are already in the manifests (see Lab 2, step 6 for the explanation). Repeat two experiments:

```bash
kubectl scale deployment/order-service --replicas=2

# readiness: the Pod stays Running but leaves the load balancer
curl -s -X POST $ORDER/admin/ready/off       # note the pod name
kubectl get pods -l app=order-service -w     # that Pod: 0/1 after ~10 s
for i in $(seq 6); do curl -s $ORDER/; echo; done    # all answers come from the other Pod
kubectl port-forward pod/<that-pod> 9090:8080 &
curl -s -X POST localhost:9090/admin/ready/on; kill %1

# liveness: the container is restarted
curl -s -X POST $ORDER/admin/live/off
kubectl get pods -l app=order-service -w     # RESTARTS 1 after ~30 s
kubectl describe pod <that-pod> | tail       # Events: Liveness probe failed ... will be restarted

kubectl scale deployment/order-service --replicas=1
```

---

## Step 6: autoscaling with the HorizontalPodAutoscaler

The HPA is **exactly the same** as on OpenShift (`gke/40-order-service-hpa.yaml`; only the comment differs): standard
Kubernetes works the same everywhere.

```bash
kubectl apply -f gke/40-order-service-hpa.yaml
kubectl get hpa
```

Watch in separate Cloud Shell tabs (the `+` next to the tab title):

```bash
kubectl get hpa order-service -w
kubectl get pods -l app=order-service -w
kubectl get nodes -w                         # new in this lab: the nodes!
```

Run JMeter **on your own machine** (Cloud Shell is too small to generate load), against the public IP (`echo $ORDER_IP`
in Cloud Shell):

```bash
jmeter -n -t jmeter/order-load.jmx -Jhost=<ORDER_IP> -Jport=8080 -Jprotocol=http \
  -Jthreads=20 -Jrampup=60 -Jduration=600 -l gke-run.jtl -e -o report-gke
```

What you should see, and what is **different from OpenShift**:

* The HPA adds order-service Pods one by one, as in Lab 2.
* Some new Pods stay **`Pending`** for a minute or two. `kubectl describe pod` shows that there is no room for them, and
  Autopilot then **adds a node** (`kubectl get nodes -w`). This is the second level of autoscaling: the **HPA scales
  Pods**, the **cluster autoscaler scales nodes**. In the OpenShift sandbox the cluster was shared and large enough, and
  you had no access to its nodes.
* After the test the HPA removes the Pods, and some minutes later Autopilot removes the nodes that are no longer needed.

Afterwards open `report-gke/index.html` → *Charts* → *Response Times Over Time* and *Transactions Per Second*, and
compare them with the OpenShift report. Where does the slower node provisioning show up?

**Question 1.** With Autopilot you pay for the *requests* of the running Pods. What does that mean for the cost of
`maxReplicas: 5` vs. `maxReplicas: 50`?
**Question 2.** Why does it make sense that a Pod waits in `Pending` instead of being started on an overloaded node?

---

## Step 7 (optional, part B): serverless with Cloud Run

Cloud Run runs a container image without any cluster: you give it an image, it gives you an https URL. It scales by
the number of **concurrent requests** per instance (not by CPU), and it scales down to **zero** when there is no traffic.

There is no database here, so we use only the database-free endpoint of order-service, `/fraud-check` (the service starts
anyway, its readiness would report the missing database, and its log shows retries: Cloud Run does not care about our
readiness endpoint).

```bash
gcloud run deploy fraud-check \
  --image=$REGISTRY/order-service:1.0 --region=$REGION --port=8080 \
  --allow-unauthenticated \
  --cpu=1 --memory=512Mi \
  --concurrency=4 \
  --min-instances=0 --max-instances=10 \
  --set-env-vars=FRAUD_CHECK_ROUNDS=200000

export RUN_URL=$(gcloud run services describe fraud-check --region=$REGION --format='value(status.url)')
curl -s $RUN_URL/fraud-check
```

`--concurrency=4` means: at most 4 requests at the same time per instance; more concurrent requests make Cloud Run start
more instances, **within seconds**.

Load from your machine (host name of `$RUN_URL`, without `https://`):

```bash
jmeter -n -t jmeter/order-load.jmx -Jhost=fraud-check-xxxxxxxx.europe-west3.run.app -Jprotocol=https -Jport=443 \
  -Jpath=/fraud-check -Jthreads=20 -Jrampup=30 -Jduration=180 -l run.jtl
```

Watch it in the Cloud Console: **Cloud Run → fraud-check → Metrics → Container instance count**. After the test the
number of instances drops back to **0**, and the next request has a **cold start** (measure it:
`curl -s -o /dev/null -w '%{time_total}\n' $RUN_URL/fraud-check` after a few idle minutes).

| | HPA on OpenShift / GKE | Cloud Run |
| --- | --- | --- |
| scales by | CPU (or memory, custom metrics) | concurrent requests per instance |
| reaction time | 30 s – minutes (metrics, stabilisation, maybe new nodes) | seconds |
| minimum | `minReplicas` ≥ 1 (always paying) | 0 (cold start on the first request) |
| you manage | Deployments, Services, probes, HPA, (cluster) | one command |
| good for | long-running services, databases next to them, full control | stateless HTTP services, spiky traffic |

**Question 3.** Why would you *not* move the PostgreSQL database to Cloud Run?

---

## Step 8: exercises

1. Lower `--concurrency` to `1` (`gcloud run services update fraud-check --region=$REGION --concurrency=1`) and repeat
   the Cloud Run test. How many instances start?
2. Set `minReplicas: 2` in the HPA. What do you gain, and what does it cost?
3. Replace the Postgres Deployment with a managed **Cloud SQL** instance (read only, do not create it: it costs more).
   Which environment variables of the services would change?

---

## Step 9: clean up (important: the cluster costs money)

```bash
gcloud run services delete fraud-check --region=$REGION --quiet
gcloud container clusters delete webshop --region=$REGION --quiet       # also deletes the load balancer and the disk
gcloud artifacts repositories delete webshop --location=$REGION --quiet
```

Or simply delete the whole project: **IAM & Admin → Settings → Shut down**. Check **Billing → Reports** the next day.

---

## Summary

| Concept | OpenShift (Lab 2) | GKE (Lab 3) |
| --- | --- | --- |
| image build and registry | BuildConfig + ImageStream in the cluster | docker + Artifact Registry |
| publishing a service | Route | Service `type: LoadBalancer` (or Ingress / Gateway) |
| probes, Deployment, Service, Secret, PVC, HPA | standard Kubernetes, identical | standard Kubernetes, identical |
| node scaling | not visible (shared sandbox) | Autopilot adds and removes nodes |
| serverless alternative | (OpenShift Serverless / Knative) | Cloud Run |
