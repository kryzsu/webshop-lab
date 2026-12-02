# Lab 1: the webshop on your own machine

**Goal:** run the three services, try their API, write a Dockerfile, and run the whole system in containers.
This is the starting point of [Lab 2 (OpenShift)](lab2-openshift.md) and [Lab 3 (Google Cloud)](lab3-gke.md).

Run every command from the `cloud_lab` folder unless stated otherwise.

---

## Part A: the plain web application

### Step 1: start a PostgreSQL server

The services need a database. Start one in a container (we install nothing else):

```bash
docker run -d --name webshop-db -p 5432:5432 \
  -e POSTGRESQL_DATABASE=webshop \
  -e POSTGRESQL_USER=webshop \
  -e POSTGRESQL_PASSWORD=webshop \
  quay.io/sclorg/postgresql-16-c9s
```

> We use Red Hat's community PostgreSQL image instead of the official `postgres` image because it also runs on OpenShift
> without changes (OpenShift starts containers with a random user ID; see Lab 2). Locally the two behave the same.

### Step 2: run catalog-service with Python

```bash
cd app
python3 -m venv .venv
source .venv/bin/activate              # Windows: .venv\Scripts\activate
pip install -r order-service/requirements.txt   # the largest of the three lists

cd catalog-service
flask --app app run --port 8081
```

The service reads its configuration from environment variables (`DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`,
`DB_PASSWORD`). The defaults (`localhost`, `5432`, `webshop`, …) match the database of step 1, so nothing has to be set.
The log line `schema 'catalog' is ready` shows that the service has created its own schema and some demo products.
The first start can take a few seconds.

Open `app/catalog-service/app.py` and find:

* the **connection pool** (`ConnectionPool`) built from environment variables: *twelve-factor* configuration,
* `init_schema()`: the service owns and creates its schema (`catalog`). It runs in a background thread and retries
  until the database is reachable, so the service **starts even if the database is down**,
* the two health endpoints `/health/live` and `/health/ready` and the `/admin/...` switches,
* the business API: `/products`.

### Step 3: try it

In a second terminal:

```bash
curl -s localhost:8081/products
curl -s localhost:8081/products/1
curl -s -X POST localhost:8081/products -H 'Content-Type: application/json' -d '{"name":"Redis cap","price":9.5}'
curl -s localhost:8081/products/999          # 404
curl -s localhost:8081/health/live
curl -s localhost:8081/health/ready
```

Now play with the health switches:

```bash
curl -s -X POST localhost:8081/admin/ready/off
curl -s -i localhost:8081/health/ready       # 503, "readiness switched off"
curl -s localhost:8081/products/1            # still works! Nothing reads the probe yet.
curl -s -X POST localhost:8081/admin/ready/on
```

Stop the database (`docker stop webshop-db`) and call `/health/live` and `/health/ready` again.

**Question 1.** Liveness stays `UP` while readiness becomes `DOWN`. Why is it *wrong* to check the database in the
liveness endpoint? (Hint: on Kubernetes a failing liveness probe **restarts** the container. Would a restart fix the
database?) Start the database again: `docker start webshop-db`.

### Step 4: run the other two services

Two more terminals (activate the virtual environment in both):

```bash
cd app/inventory-service && flask --app app run --port 8082
cd app/order-service     && flask --app app run --port 8080
```

order-service finds the others at `CATALOG_URL=http://localhost:8081` and `INVENTORY_URL=http://localhost:8082`
(defaults). Place an order:

```bash
curl -s localhost:8082/stock/3
curl -s -X POST localhost:8080/orders -H 'Content-Type: application/json' \
     -d '{"customerId": 7, "productId": 3, "quantity": 2}'
curl -s localhost:8082/stock/3                # reserved went up by 2
curl -s localhost:8080/orders
curl -s -X POST localhost:8080/orders -H 'Content-Type: application/json' -d '{"customerId": 7, "productId": 99}'
curl -s -X POST localhost:8080/orders -H 'Content-Type: application/json' \
     -d '{"customerId": 7, "productId": 1, "quantity": 5000000}'      # 409: out of stock
```

Read `place_order()` in `app/order-service/app.py`. Compare it with the Java `OrderService` of the book: the other
services are reached only through their REST API, with a timeout; the stock is reserved with one atomic `UPDATE` in
inventory-service; and if saving the order fails, the reservation is released (compensation).

Measure the fake, CPU-heavy fraud check:

```bash
curl -s 'localhost:8080/fraud-check?rounds=100000'
curl -s 'localhost:8080/fraud-check?rounds=400000'
```

Every service also has a small web page for the browser, `/ui`, with buttons for the same calls (this is what the
console-only labs use instead of curl). Open <http://localhost:8080/ui>, place an order and press **readiness OFF**.

Stop the three services with Ctrl+C and the database with `docker rm -f webshop-db`.

---

## Part B: the same application in containers

### Step 5: the Dockerfile

Every service has the same Dockerfile, `app/catalog-service/Dockerfile`:

```dockerfile
FROM mirror.gcr.io/library/python:3.12-slim       # official python image (through Google's Docker Hub mirror)

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py ui.py ./

USER 1001
EXPOSE 8080
CMD ["gunicorn", "--bind", "0.0.0.0:8080", "--workers", "1", "--threads", "8", \
     "--access-logfile", "-", "app:app"]
```

| Line | Why |
| --- | --- |
| `python:3.12-slim` | small Debian-based image with Python; *slim* has no compilers, which is enough because `psycopg[binary]` is a prebuilt wheel |
| `PYTHONDONTWRITEBYTECODE` | Python does not try to write `.pyc` files: on OpenShift the user may not be allowed to write `/app` |
| `PYTHONUNBUFFERED` | log lines appear immediately in `docker logs` / `oc logs` |
| `COPY requirements.txt` before `COPY app.py` | layer caching: changing the code does not reinstall the dependencies |
| `USER 1001` | never run as root. OpenShift goes further and uses a *random* UID; the image works with it because it writes nothing |
| `gunicorn` | a production WSGI server instead of Flask's development server. *One* worker process, so the in-memory health switches belong to the whole container, with 8 threads, so a health check still gets a thread when the others are busy |
| port `8080` | unprivileged port (< 1024 would need root) |

**Exercise.** Remove the `COPY requirements.txt` / `RUN pip install` order (copy everything at once), change one line in
`app.py` and rebuild. What happens to the build time? Restore the original.

### Step 6: build and run one container

```bash
cd app
docker build -t webshop/catalog-service:1.0 catalog-service
docker images | grep webshop

docker network create webshop
docker run -d --name postgres --network webshop \
  -e POSTGRESQL_DATABASE=webshop -e POSTGRESQL_USER=webshop -e POSTGRESQL_PASSWORD=webshop \
  quay.io/sclorg/postgresql-16-c9s

docker run --rm -p 8081:8080 --network webshop -e DB_HOST=postgres webshop/catalog-service:1.0
```

In another terminal: `curl -s localhost:8081/products` and `curl -s localhost:8081/`. The `pod` field now shows the
container ID.

Notice that `DB_HOST` is `postgres`, the *container name*: inside a Docker network, containers find each other by name.
On Kubernetes and OpenShift the same role is played by the name of the **Service**.

**Simulate OpenShift:** stop the container (Ctrl+C) and run it with a random user ID and group 0, as OpenShift does:

```bash
docker run --rm -p 8081:8080 --network webshop -e DB_HOST=postgres --user 1000770000:0 webshop/catalog-service:1.0
```

It still works. Clean up: `docker rm -f postgres && docker network rm webshop`.

> **Apple Silicon (M1–M4) Macs:** images built on your Mac are `arm64`, while most cloud nodes are `amd64`. If you push a
> locally built image to a cloud registry, build it with `docker buildx build --platform linux/amd64 ...`. In Lab 2 and 3
> the images are built *in the cloud*, so this does not matter there.

### Step 7: the whole system with Docker Compose

`app/docker-compose.yml` describes the database and the three services. Look at it: the services get the database
address and the other services' URLs from environment variables, exactly as on Kubernetes later.

```bash
cd app
docker compose up --build -d
docker compose ps
docker compose logs -f order-service           # Ctrl+C to stop following

curl -s -X POST localhost:8080/orders -H 'Content-Type: application/json' -d '{"customerId":1,"productId":2}'
docker compose exec postgres psql -d webshop -c '\dn'          # the three schemas
docker compose exec postgres psql -d webshop -c 'select * from ordering.orders'
```

### Step 8: a first load test (why scaling is needed)

Run the JMeter test plan from the `cloud_lab` folder, without the GUI, against the local order-service with
2, then 8, then 16 virtual users, 20 seconds each:

```bash
for t in 2 8 16; do
  jmeter -n -t jmeter/order-load.jmx -Jthreads=$t -Jrampup=2 -Jduration=20 -l local-$t.jtl | grep 'summary ='
done
```

Measured on a laptop (Apple M-series):

```text
summary =    571 in 00:00:20 =   28.5/s Avg:    67 ...    (2 threads)
summary =    593 in 00:00:20 =   29.5/s Avg:   258 ...    (8 threads)
summary =    584 in 00:00:20 =   28.5/s Avg:   528 ...    (16 threads)
```

**Question 2.** With more users the throughput (`/s`) does not grow at all; only the average response time (`Avg`, in
milliseconds) does. Why? (Hint: how many CPU cores can *one* Python process with a global interpreter lock use for the fraud check?)
What would help? Lab 2 answers this with **more replicas**, started automatically.

The test plan can also be opened in the JMeter GUI (`jmeter -t jmeter/order-load.jmx`); its parameters are listed at the
top of the file.

Stop everything: `docker compose down` (add `-v` to delete the database volume as well).

---

## Checklist

* [ ] I can explain the difference between the liveness and the readiness endpoint.
* [ ] I know which environment variables configure each service.
* [ ] I can build an image and run it with a random UID.
* [ ] I have seen that one order-service container cannot handle unlimited load.

Next: [Lab 2: OpenShift](lab2-openshift.md) or [Lab 3: Google Cloud](lab3-gke.md).
