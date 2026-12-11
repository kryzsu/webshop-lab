"""Publishing the ProductOutOfStock event to Kafka (Lab 4).

When an order fails because inventory-service has not enough stock, order-service publishes a ProductOutOfStock event
to the topic ``product-out-of-stock``. producer-notifier listens to it and "emails" the producer of the product.
The event carries every product parameter the notifier needs (event-carried state transfer), so the notifier never
has to call catalog-service back.

Kafka is optional: without KAFKA_BOOTSTRAP_SERVERS nothing is published, and the service behaves exactly like the
Lab 1-3 version.

DELIVERY_GUARANTEE selects the producer settings:

  at-most-once   acks=0, no retries: "fire and forget". The broker does not even confirm the write. A message that
                 cannot be sent within 5 seconds (for example because the broker is down) is dropped.
  at-least-once  acks=all, idempotent producer: the message is resent until the broker has confirmed it (for up to
                 2 minutes). enable.idempotence makes sure that a resent message is not written into the topic twice.
                 Until it is confirmed, the message lives only in the memory of this process (see the outbox pattern).
"""
import json
import os
import socket
import threading
import uuid
from datetime import datetime, timezone

BOOTSTRAP_SERVERS = os.getenv("KAFKA_BOOTSTRAP_SERVERS", "")
TOPIC = os.getenv("OUT_OF_STOCK_TOPIC", "product-out-of-stock")
GUARANTEE = os.getenv("DELIVERY_GUARANTEE", "at-least-once")

PRODUCER_SETTINGS = {
    "at-most-once": {"acks": "0", "enable.idempotence": False, "retries": 0, "message.timeout.ms": 5000},
    "at-least-once": {"acks": "all", "enable.idempotence": True, "message.timeout.ms": 120000},
}

producer = None


def on_delivery(err, msg):
    """Called (from the poll thread below) once the fate of a message is known."""
    event = json.loads(msg.value())
    what = f"{event['eventType']} {event['eventId']} product={event['productId']}"
    if err is not None:
        print(f"[kafka] LOST {what}: {err}", flush=True)
    elif GUARANTEE == "at-most-once":
        # acks=0: the broker sends no answer, so the producer does not even know the offset (-1)
        print(f"[kafka] sent, not confirmed (acks=0) {what} partition={msg.partition()}", flush=True)
    else:
        print(f"[kafka] delivered {what} partition={msg.partition()} offset={msg.offset()}", flush=True)


def serve_delivery_reports():
    while True:
        producer.poll(1)  # runs on_delivery for every message that has been confirmed or given up


if BOOTSTRAP_SERVERS:
    from confluent_kafka import Producer

    if GUARANTEE not in PRODUCER_SETTINGS:
        raise ValueError(f"DELIVERY_GUARANTEE must be one of {list(PRODUCER_SETTINGS)}, not {GUARANTEE!r}")
    producer = Producer({"bootstrap.servers": BOOTSTRAP_SERVERS, "client.id": socket.gethostname(),
                         **PRODUCER_SETTINGS[GUARANTEE]})
    threading.Thread(target=serve_delivery_reports, daemon=True).start()
    print(f"[kafka] publishing to '{TOPIC}' on {BOOTSTRAP_SERVERS}, guarantee: {GUARANTEE} "
          f"{PRODUCER_SETTINGS[GUARANTEE]}", flush=True)


def publish_product_out_of_stock(product, requested_quantity):
    """Returns the id of the event, or None if Kafka is not configured. Never blocks the HTTP request: the message is
    only put into the producer's buffer; on_delivery reports later whether it reached the broker."""
    if producer is None:
        return None
    event = {
        "eventType": "ProductOutOfStock",
        "eventId": str(uuid.uuid4()),          # lets a consumer recognise a redelivered event
        "occurredAt": datetime.now(timezone.utc).isoformat(),
        "productId": product["id"],
        "productName": product["name"],
        "unitPrice": product["price"],
        "requestedQuantity": requested_quantity,
        "source": socket.gethostname(),
    }
    try:
        # key = product id: every event of the same product goes to the same partition, so they stay in order
        producer.produce(TOPIC, key=str(product["id"]), value=json.dumps(event), on_delivery=on_delivery)
    except Exception as exc:  # e.g. BufferError: the local buffer is full because the broker has been down for long
        print(f"[kafka] LOST {event['eventType']} {event['eventId']} product={product['id']}: {exc}", flush=True)
    return event["eventId"]
