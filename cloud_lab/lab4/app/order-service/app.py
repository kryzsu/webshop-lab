"""order-service: places orders.

Owns the database schema ``ordering``. Reads products from catalog-service and reserves stock in inventory-service through
their REST APIs, then saves the order in its own schema.

Placing an order also runs a *fake fraud check*: a deliberately CPU-heavy computation (FRAUD_CHECK_ROUNDS rounds of SHA-256).
It stands for any expensive business logic (scoring, pricing, image processing...) and is what makes the service CPU-bound,
so that the HorizontalPodAutoscaler has a reason to start more replicas under load.

Lab 4 version: if an order fails because of missing stock, a ProductOutOfStock event is published to Kafka (events.py).
"""
import hashlib
import os
import socket
import threading
import time

import requests
from flask import Flask, jsonify, request
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

import events
import ui

SERVICE = "order-service"
POD = socket.gethostname()

CATALOG_URL = os.getenv("CATALOG_URL", "http://localhost:8081")
INVENTORY_URL = os.getenv("INVENTORY_URL", "http://localhost:8082")
FRAUD_CHECK_ROUNDS = int(os.getenv("FRAUD_CHECK_ROUNDS", "100000"))
HTTP_TIMEOUT = 3  # seconds; never wait forever for another service

app = Flask(__name__)
http = requests.Session()  # keeps connections to the other services open

CONNINFO = (
    f"host={os.getenv('DB_HOST', 'localhost')} port={os.getenv('DB_PORT', '5432')} "
    f"dbname={os.getenv('DB_NAME', 'webshop')} user={os.getenv('DB_USER', 'webshop')} "
    f"password={os.getenv('DB_PASSWORD', 'webshop')} connect_timeout=3"
)
# check_connection: a connection broken by a database restart is replaced instead of failing a request
pool = ConnectionPool(CONNINFO, min_size=1, max_size=4, timeout=5, kwargs={"row_factory": dict_row},
                      check=ConnectionPool.check_connection, open=True)

SCHEMA = """
CREATE SCHEMA IF NOT EXISTS ordering;
CREATE TABLE IF NOT EXISTS ordering.orders (
    id             BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    customer_id    BIGINT         NOT NULL,   -- owned by a customer service: no FK
    product_id     BIGINT         NOT NULL,   -- owned by catalog-service: no FK
    product_name   VARCHAR(200)   NOT NULL,   -- snapshot at order time
    unit_price     NUMERIC(10, 2) NOT NULL,   -- snapshot at order time
    quantity       INT            NOT NULL CHECK (quantity > 0),
    reservation_id BIGINT         NOT NULL,   -- from inventory-service
    fraud_score    INT            NOT NULL,
    served_by      VARCHAR(100)   NOT NULL,   -- which replica placed the order
    created_at     TIMESTAMPTZ    NOT NULL DEFAULT now()
);
"""

STARTED = time.monotonic()
STARTUP_DELAY = float(os.getenv("STARTUP_DELAY_SECONDS", "0"))
state = {"live": True, "ready": True, "schema": False}


def init_schema():
    while not state["schema"]:
        try:
            with pool.connection() as conn:
                conn.execute(SCHEMA)
            state["schema"] = True
            app.logger.warning("schema 'ordering' is ready")
        except Exception as exc:
            app.logger.warning("schema init failed, retrying: %s", exc)
            time.sleep(2)


threading.Thread(target=init_schema, daemon=True).start()


@app.after_request
def served_by(response):
    response.headers["X-Served-By"] = POD
    return response


@app.get("/")
def info():
    return jsonify(service=SERVICE, pod=POD, fraudCheckRounds=FRAUD_CHECK_ROUNDS)


@app.get("/ui")
def browser_ui():
    """Lab helper: a small web page to call the API from a browser (see ui.py)."""
    return ui.page(SERVICE, POD, """<section>
  <h2>Place an order</h2>
  customer <input id="cid" value="1">
  product (1-5) <input id="oprod" value="3">
  quantity <input id="qty" value="1">
  <button onclick="call('POST', '/orders', {customerId: Number(val('cid')), productId: Number(val('oprod')), quantity: Number(val('qty'))})">POST /orders</button><br>
  <button onclick="call('GET', '/orders?limit=10')">last 10 orders</button>
  <button onclick="call('GET', '/orders/stats')">orders per pod</button>
</section>
<section>
  <h2>Fake fraud check (CPU-heavy)</h2>
  rounds <input id="rounds" value="200000">
  <button onclick="call('GET', '/fraud-check?rounds=' + val('rounds'))">GET /fraud-check</button>
</section>""")


@app.get("/health/live")
def live():
    if not state["live"]:
        return jsonify(status="DOWN", pod=POD, reason="liveness switched off"), 500
    return jsonify(status="UP", pod=POD)


@app.get("/health/ready")
def ready():
    """Checks only OUR OWN database. catalog-service and inventory-service are deliberately not checked: if they were,
    one failing service would take every service that calls it out of the load balancer (cascading failure)."""
    problems = []
    if time.monotonic() - STARTED < STARTUP_DELAY:
        problems.append("warming up")
    if not state["ready"]:
        problems.append("readiness switched off")
    if not state["schema"]:
        problems.append("schema not initialised")
    else:
        try:
            with pool.connection(timeout=2) as conn:
                conn.execute("SELECT 1")
        except Exception as exc:
            problems.append(f"database: {exc}")
    if problems:
        return jsonify(status="DOWN", pod=POD, problems=problems), 503
    return jsonify(status="UP", pod=POD)


@app.post("/admin/<probe>/<switch>")
def admin(probe, switch):
    if probe not in ("live", "ready") or switch not in ("on", "off"):
        return jsonify(error="use /admin/live|ready/on|off"), 400
    state[probe] = switch == "on"
    return jsonify(pod=POD, live=state["live"], ready=state["ready"])


# --------------------------------------------------------------------------------------------------------------------
# The fake, CPU-heavy part
# --------------------------------------------------------------------------------------------------------------------
def fraud_score(customer_id, product_id, quantity, rounds):
    """Fake fraud check: a fixed amount of pure CPU work. Returns a 'score' between 0 and 99."""
    digest = f"{customer_id}:{product_id}:{quantity}".encode()
    for _ in range(rounds):
        digest = hashlib.sha256(digest).digest()
    return digest[0] % 100


@app.route("/fraud-check", methods=["GET", "POST"])
def fraud_check():
    """Runs only the CPU-heavy part, without the database and the other services. Handy for measuring one call:
    curl 'http://localhost:8080/fraud-check?rounds=200000'
    (POST is accepted too, so the JMeter plan can call it with -Jpath=/fraud-check)"""
    rounds = int(request.args.get("rounds", FRAUD_CHECK_ROUNDS))
    start = time.perf_counter()
    score = fraud_score(request.args.get("customerId", 1), 1, 1, rounds)
    return jsonify(pod=POD, rounds=rounds, score=score, millis=round((time.perf_counter() - start) * 1000, 1))


# --------------------------------------------------------------------------------------------------------------------
# Business API
# --------------------------------------------------------------------------------------------------------------------
def to_json(row):
    return {
        "id": row["id"], "customerId": row["customer_id"], "productId": row["product_id"],
        "productName": row["product_name"], "unitPrice": float(row["unit_price"]), "quantity": row["quantity"],
        "reservationId": row["reservation_id"], "fraudScore": row["fraud_score"], "servedBy": row["served_by"],
        "createdAt": row["created_at"].isoformat(),
    }


@app.post("/orders")
def place_order():
    body = request.get_json(force=True)
    customer_id, product_id = int(body["customerId"]), int(body["productId"])
    quantity = int(body.get("quantity", 1))

    # 1. read data owned by another service through its API
    try:
        resp = http.get(f"{CATALOG_URL}/products/{product_id}", timeout=HTTP_TIMEOUT)
    except requests.RequestException as exc:
        return jsonify(error=f"catalog-service unavailable: {exc}"), 503
    if resp.status_code == 404:
        return jsonify(error=f"unknown product {product_id}"), 404
    if resp.status_code != 200:
        return jsonify(error=f"catalog-service answered {resp.status_code}"), 502
    product = resp.json()

    # 2. the expensive business logic (fake)
    score = fraud_score(customer_id, product_id, quantity, FRAUD_CHECK_ROUNDS)

    # 3. reserve the stock in inventory-service
    try:
        resp = http.post(f"{INVENTORY_URL}/reservations", json={"productId": product_id, "quantity": quantity},
                         timeout=HTTP_TIMEOUT)
    except requests.RequestException as exc:
        return jsonify(error=f"inventory-service unavailable: {exc}"), 503
    if resp.status_code == 409:
        # tell the world (Lab 4): producer-notifier asks the producer of the product for more
        event_id = events.publish_product_out_of_stock(product, quantity)
        return jsonify(error="out of stock", productId=product_id, event=event_id), 409
    if resp.status_code != 201:
        return jsonify(error=f"inventory-service answered {resp.status_code}"), 502
    reservation_id = resp.json()["id"]

    # 4. change only our own database, in one local transaction
    try:
        with pool.connection() as conn:
            row = conn.execute(
                "INSERT INTO ordering.orders (customer_id, product_id, product_name, unit_price, quantity, "
                "reservation_id, fraud_score, served_by) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING *",
                (customer_id, product_id, product["name"], product["price"], quantity, reservation_id, score, POD),
            ).fetchone()
    except Exception:
        # compensation: the order could not be saved, so give the reserved stock back
        try:
            http.delete(f"{INVENTORY_URL}/reservations/{reservation_id}", timeout=HTTP_TIMEOUT)
        except requests.RequestException:
            app.logger.error("could not release reservation %s", reservation_id)
        raise
    return jsonify(to_json(row)), 201


@app.get("/orders")
def list_orders():
    limit = int(request.args.get("limit", 20))
    with pool.connection() as conn:
        rows = conn.execute("SELECT * FROM ordering.orders ORDER BY id DESC LIMIT %s", (limit,)).fetchall()
    return jsonify([to_json(r) for r in rows])


@app.get("/orders/<int:order_id>")
def get_order(order_id):
    with pool.connection() as conn:
        row = conn.execute("SELECT * FROM ordering.orders WHERE id = %s", (order_id,)).fetchone()
    if row is None:
        return jsonify(error=f"order {order_id} not found"), 404
    return jsonify(to_json(row))


@app.get("/orders/stats")
def stats():
    """How many orders did each replica place? Shows the load balancing after scaling out."""
    with pool.connection() as conn:
        rows = conn.execute(
            "SELECT served_by, count(*) AS orders FROM ordering.orders GROUP BY served_by ORDER BY 2 DESC"
        ).fetchall()
    return jsonify({r["served_by"]: r["orders"] for r in rows})
