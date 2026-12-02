"""inventory-service: quantity on hand and reserved quantity of every product.

Owns the database schema ``inventory``. A reservation is one atomic conditional UPDATE, so the same unit of stock is never
reserved twice, even when several replicas of the service run at the same time.
"""
import os
import socket
import threading
import time

from flask import Flask, jsonify, request
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

import ui

SERVICE = "inventory-service"
POD = socket.gethostname()

app = Flask(__name__)

CONNINFO = (
    f"host={os.getenv('DB_HOST', 'localhost')} port={os.getenv('DB_PORT', '5432')} "
    f"dbname={os.getenv('DB_NAME', 'webshop')} user={os.getenv('DB_USER', 'webshop')} "
    f"password={os.getenv('DB_PASSWORD', 'webshop')} connect_timeout=3"
)
# check_connection: a connection broken by a database restart is replaced instead of failing a request
pool = ConnectionPool(CONNINFO, min_size=1, max_size=4, timeout=5, kwargs={"row_factory": dict_row},
                      check=ConnectionPool.check_connection, open=True)

SCHEMA = """
CREATE SCHEMA IF NOT EXISTS inventory;
CREATE TABLE IF NOT EXISTS inventory.stock (
    product_id BIGINT PRIMARY KEY,               -- owned by catalog-service: no FK
    on_hand    INT NOT NULL CHECK (on_hand >= 0),
    reserved   INT NOT NULL DEFAULT 0 CHECK (reserved >= 0)
);
CREATE TABLE IF NOT EXISTS inventory.reservation (
    id         BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    product_id BIGINT      NOT NULL REFERENCES inventory.stock (product_id),
    quantity   INT         NOT NULL CHECK (quantity > 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- plenty of stock, so that a load test does not run out of it
INSERT INTO inventory.stock (product_id, on_hand)
SELECT id, 1000000 FROM generate_series(1, 5) AS id
ON CONFLICT (product_id) DO NOTHING;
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
            app.logger.warning("schema 'inventory' is ready")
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
    return jsonify(service=SERVICE, pod=POD)


@app.get("/ui")
def browser_ui():
    """Lab helper: a small web page to call the API from a browser (see ui.py)."""
    return ui.page(SERVICE, POD, """<section>
  <h2>Stock</h2>
  product id <input id="sid" value="1">
  <button onclick="call('GET', '/stock/' + val('sid'))">GET /stock/{id}</button><br>
  on hand <input id="onhand" value="100">
  <button onclick="call('PUT', '/stock/' + val('sid'), {onHand: Number(val('onhand'))})">PUT /stock/{id}</button>
</section>""")


@app.get("/health/live")
def live():
    if not state["live"]:
        return jsonify(status="DOWN", pod=POD, reason="liveness switched off"), 500
    return jsonify(status="UP", pod=POD)


@app.get("/health/ready")
def ready():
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
# Business API
# --------------------------------------------------------------------------------------------------------------------
@app.get("/stock/<int:product_id>")
def get_stock(product_id):
    with pool.connection() as conn:
        row = conn.execute(
            "SELECT product_id, on_hand, reserved, on_hand - reserved AS available "
            "FROM inventory.stock WHERE product_id = %s",
            (product_id,),
        ).fetchone()
    if row is None:
        return jsonify(error=f"no stock record for product {product_id}"), 404
    return jsonify(productId=row["product_id"], onHand=row["on_hand"], reserved=row["reserved"],
                   available=row["available"])


@app.put("/stock/<int:product_id>")
def set_stock(product_id):
    """Create or overwrite the quantity on hand (e.g. for a product created in the catalog)."""
    on_hand = int(request.get_json(force=True)["onHand"])
    with pool.connection() as conn:
        conn.execute(
            "INSERT INTO inventory.stock (product_id, on_hand) VALUES (%s, %s) "
            "ON CONFLICT (product_id) DO UPDATE SET on_hand = EXCLUDED.on_hand",
            (product_id, on_hand),
        )
    return get_stock(product_id)


@app.post("/reservations")
def reserve():
    body = request.get_json(force=True)
    product_id, quantity = int(body["productId"]), int(body["quantity"])
    with pool.connection() as conn, conn.transaction():
        # check and change in ONE statement: no read-check-write race between replicas
        updated = conn.execute(
            "UPDATE inventory.stock SET reserved = reserved + %s "
            "WHERE product_id = %s AND on_hand - reserved >= %s",
            (quantity, product_id, quantity),
        ).rowcount
        if updated == 0:
            return jsonify(error="not enough stock", productId=product_id), 409
        row = conn.execute(
            "INSERT INTO inventory.reservation (product_id, quantity) VALUES (%s, %s) RETURNING id",
            (product_id, quantity),
        ).fetchone()
    return jsonify(id=row["id"], productId=product_id, quantity=quantity), 201


@app.delete("/reservations/<int:reservation_id>")
def release(reservation_id):
    """Compensation: give the reserved stock back (called by order-service if saving the order fails)."""
    with pool.connection() as conn, conn.transaction():
        row = conn.execute(
            "DELETE FROM inventory.reservation WHERE id = %s RETURNING product_id, quantity", (reservation_id,)
        ).fetchone()
        if row is None:
            return jsonify(error=f"reservation {reservation_id} not found"), 404
        conn.execute(
            "UPDATE inventory.stock SET reserved = reserved - %s WHERE product_id = %s",
            (row["quantity"], row["product_id"]),
        )
    return "", 204
