# Cloud lab: the webshop microservices on OpenShift and on Google Cloud

This lab puts the example of the *Microservices* chapter (catalog, inventory and order services) into practice.
The services are small Python (Flask) applications, so the lab is about the platform, not the framework:

* running and containerising the services,
* deploying them to **Red Hat OpenShift** (the free Developer Sandbox) and to **Google Kubernetes Engine**,
* **liveness and readiness probes**: what they are for and what happens when they fail,
* **automatic horizontal scaling** (HorizontalPodAutoscaler) under a JMeter load test,
* **events with Kafka**: a `ProductOutOfStock` event, a consumer microservice, and the **at-most-once** and
  **at-least-once** delivery guarantees, tried out by crashing the consumer and the broker.

## The labs

| Lab | What you do | Time |
| --- | --- | --- |
| [Lab 1: local](lab1-local.md) | run the services with Python, write the Dockerfile, run everything with Docker Compose | 45 min |
| Lab 2: OpenShift: [command line](lab2-openshift.md) or [web console](lab2-openshift-ui.md) | build and deploy on the OpenShift Developer Sandbox, probes, autoscaling with JMeter | 90 min |
| Lab 3: Google Cloud: [command line](lab3-gke.md) or [web console](lab3-gke-ui.md) | the same on GKE Autopilot, then the serverless alternative: Cloud Run | 90 min |
| [Lab 4: Kafka on OpenShift](lab4/lab4-kafka.md) | Kafka broker, `ProductOutOfStock` event, producer-notifier consumer, at-most-once vs. at-least-once | 90 min |

Lab 1 is required for both others; labs 2 and 3 are independent of each other. Lab 4 builds on Lab 2 (steps 0–3). Labs 2 and 3 come in two versions with
the same steps: the **command-line** version (`oc`, `kubectl`, `gcloud`, `curl`, all reproducible and scriptable) and the
**web console** version (everything is clicked in the browser; the services' `/ui` pages replace curl, and JMeter runs
in its GUI).

## Architecture

```mermaid
flowchart LR
    client([curl / JMeter]) -->|POST /orders| order[order-service]
    order -->|GET /products/id| catalog[catalog-service]
    order -->|POST /reservations| inventory[inventory-service]
    catalog --> db[(PostgreSQL)]
    inventory --> db
    order --> db
```

| Service | Owns schema | API |
| --- | --- | --- |
| catalog-service | `catalog` | `GET /products`, `GET /products/{id}`, `POST /products` |
| inventory-service | `inventory` | `GET/PUT /stock/{productId}`, `POST /reservations`, `DELETE /reservations/{id}` |
| order-service | `ordering` | `POST /orders`, `GET /orders`, `GET /orders/{id}`, `GET /orders/stats`, `GET /fraud-check` |
| producer-notifier (Lab 4) | – | none: consumes `ProductOutOfStock` from the Kafka topic `product-out-of-stock` and "emails" the producer |

In Lab 4 a new version of order-service (in `lab4/app/order-service`) publishes a `ProductOutOfStock` event to Kafka
when an order fails for lack of stock. Everything of Lab 4 is in the `lab4` folder; the files of Labs 1–3 are unchanged.

Every service also has:

| Endpoint | Purpose |
| --- | --- |
| `GET /` | service name and the name of the Pod (container) that answered |
| `GET /ui` | a small web page with buttons for every call below and for the service's own API (no curl needed) |
| `GET /health/live` | **liveness**: is the process working at all? Never checks other systems. |
| `GET /health/ready` | **readiness**: can this replica serve requests now? Checks its own database. |
| `POST /admin/live/off`, `/on` | lab helper: make the liveness probe of *this replica* fail |
| `POST /admin/ready/off`, `/on` | lab helper: make the readiness probe of *this replica* fail |

Every response carries an `X-Served-By` header with the Pod name, so you can see the load balancing.

**Simplifications compared with the book.** The book gives every service its own database server. Here, to keep the
lab small, there is *one* PostgreSQL server, and every service owns a separate *schema* in it and never touches the
others' schemas. The services create their schema themselves at startup (instead of Flyway migrations). There is no
outbox; messaging appears only in Lab 4.

### The "special" part: why does order-service need to scale?

Placing an order runs a **fake fraud check**: `FRAUD_CHECK_ROUNDS` rounds of SHA-256 hashing, a fixed amount of pure CPU
work per order (about 30–60 ms per 100 000 rounds on one core). It stands for any expensive business logic (scoring,
pricing, PDF or image generation). Because of it, order-service is **CPU-bound**: one Pod can place only a limited number
of orders per second. Under load its CPU usage rises, the HorizontalPodAutoscaler starts more Pods, and the throughput
grows, which is exactly what the lab wants to show. `GET /fraud-check?rounds=N` runs only this part, without the database.

## Folder structure

```
cloud_lab/
├── app/
│   ├── catalog-service/      app.py, ui.py (the /ui page), requirements.txt, Dockerfile
│   ├── inventory-service/    the same files
│   ├── order-service/        the same files
│   └── docker-compose.yml    the whole system locally
├── openshift/                manifests for Lab 2 (Deployment, Service, Route, HPA)
├── gke/                      manifests for Lab 3 (Deployment with probes, Service, HPA)
├── jmeter/order-load.jmx     load test (parameters with -J..., see the file header)
├── lab4/                     Lab 4: the new order-service, producer-notifier, Kafka manifests, lab4-kafka.md
└── lab1-local.md, lab2-openshift(-ui).md, lab3-gke(-ui).md
```

## Tools you need

| Tool | Lab | Install (macOS / Linux / Windows) |
| --- | --- | --- |
| Python 3.11+ | 1 | python.org, `brew install python` |
| Docker Desktop or Podman | 1, (3) | docker.com, `brew install podman` |
| `curl` | all | preinstalled on macOS/Linux, Windows 10+ |
| Apache JMeter 5.6 (needs Java 17+) | 1–3 | jmeter.apache.org, `brew install jmeter` |
| `oc` (OpenShift CLI) | 2, 4 | from the OpenShift console: **?** → *Command Line Tools*, or `brew install openshift-cli` |
| Google Cloud account | 3 | everything else runs in Cloud Shell in the browser |

The commands in the labs are written for a Unix shell (macOS, Linux, WSL or Git Bash on Windows) and are run from the
`cloud_lab` folder unless stated otherwise.
