"""producer-notifier: emails the producer of a product that has run out of stock.

Listens to the ProductOutOfStock events of the topic ``product-out-of-stock`` (published by order-service) as the
consumer group ``producer-notifier``. Sending the "email" is a line on the standard output after EMAIL_SECONDS of work.
The service owns no data and offers no business API: it only reacts to events.

DELIVERY_GUARANTEE decides WHEN the offset of a message is committed, i.e. when Kafka is told "done, never give this
message to the group again":

  at-most-once   commit BEFORE processing. A crash during processing loses the message: after the restart the
                 consumer continues after the committed offset, so that email is never sent.
  at-least-once  commit AFTER processing. A crash after the email was sent but before the commit makes Kafka deliver
                 the message again, so that email is sent twice. Never lost, but possibly duplicated.
  auto           Kafka's default: enable.auto.commit=true, the offsets are committed in the background every 5 s.
                 Which guarantee is that? (Lab 4, exercise)

Lab helpers (HTTP on port 8080; a real consumer would need only the probes):
  GET  /                           guarantee, assigned partitions, counters, the last emails of this process
  GET  /health/live, /health/ready probes
  POST /admin/crash/before-email   the next event crashes the process just before the email is sent
  POST /admin/crash/after-email    the next event crashes the process just after the email is sent
  POST /admin/crash/off            disarm
"""
import json
import os
import signal
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from confluent_kafka import Consumer

SERVICE = "producer-notifier"
POD = socket.gethostname()

BOOTSTRAP_SERVERS = os.getenv("KAFKA_BOOTSTRAP_SERVERS", "localhost:9092")
TOPIC = os.getenv("OUT_OF_STOCK_TOPIC", "product-out-of-stock")
GROUP = os.getenv("CONSUMER_GROUP", "producer-notifier")
GUARANTEE = os.getenv("DELIVERY_GUARANTEE", "at-least-once")
EMAIL_SECONDS = float(os.getenv("EMAIL_SECONDS", "3"))  # how long "sending an email" takes
if GUARANTEE not in ("at-most-once", "at-least-once", "auto"):
    raise SystemExit(f"DELIVERY_GUARANTEE must be at-most-once, at-least-once or auto, not {GUARANTEE!r}")

state = {"running": True, "last_poll": time.monotonic(), "partitions": [], "received": 0, "emails": 0,
         "crash": None, "last_emails": []}


def log(text):
    print(f"[{GUARANTEE}] {text}", flush=True)


consumer = Consumer({
    "bootstrap.servers": BOOTSTRAP_SERVERS,
    "group.id": GROUP,
    "client.id": POD,
    "auto.offset.reset": "earliest",                 # a new group starts at the oldest message, not at the end
    "enable.auto.commit": GUARANTEE == "auto",       # otherwise WE decide when to commit (see handle())
    "session.timeout.ms": 10000,                     # a crashed consumer is noticed after 10 s (default: 45 s)
})


# --------------------------------------------------------------------------------------------------------------------
# Processing one event
# --------------------------------------------------------------------------------------------------------------------
def commit(msg, when):
    """Synchronous commit of the offset AFTER this message (msg.offset() + 1): the next one the group will get."""
    consumer.commit(message=msg, asynchronous=False)
    log(f"offset {msg.offset() + 1} committed for partition {msg.partition()} ({when} processing)")


def crash_if_armed(point):
    if state["crash"] == point:
        log(f"!!! simulated CRASH {point.replace('-', ' ')} !!! (the process is killed, no commit, no clean shutdown)")
        os._exit(1)  # like kill -9 / OOM kill: nothing else runs, the container is restarted


def handle(msg):
    event = json.loads(msg.value())
    state["received"] += 1
    log(f"received {event['eventType']} {event['eventId']} partition={msg.partition()} offset={msg.offset()}")

    if GUARANTEE == "at-most-once":
        commit(msg, "before")

    crash_if_armed("before-email")
    time.sleep(EMAIL_SECONDS)  # talking to the mail server
    log(f"email is sent to the product producer: productId={event['productId']}, "
        f"productName='{event['productName']}', unitPrice={event['unitPrice']}, "
        f"requestedQuantity={event['requestedQuantity']}, occurredAt={event['occurredAt']}, "
        f"eventId={event['eventId']}")
    state["emails"] += 1
    state["last_emails"] = ([{"eventId": event["eventId"], "productId": event["productId"],
                              "productName": event["productName"], "partition": msg.partition(),
                              "offset": msg.offset()}] + state["last_emails"])[:10]
    crash_if_armed("after-email")

    if GUARANTEE == "at-least-once":
        commit(msg, "after")


# --------------------------------------------------------------------------------------------------------------------
# HTTP: probes and lab helpers
# --------------------------------------------------------------------------------------------------------------------
class Http(BaseHTTPRequestHandler):
    def answer(self, status, body):
        data = json.dumps(body, indent=2).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/":
            self.answer(200, {"service": SERVICE, "pod": POD, "guarantee": GUARANTEE, "topic": TOPIC, "group": GROUP,
                              "assignedPartitions": state["partitions"], "received": state["received"],
                              "emailsSent": state["emails"], "crashArmed": state["crash"],
                              "lastEmails": state["last_emails"]})
        elif self.path in ("/health/live", "/health/ready"):
            # live = the consumer loop still polls (it polls every second, an email takes EMAIL_SECONDS)
            if time.monotonic() - state["last_poll"] > EMAIL_SECONDS + 30:
                self.answer(500, {"status": "DOWN", "pod": POD, "reason": "consumer loop is stuck"})
            else:
                self.answer(200, {"status": "UP", "pod": POD})
        else:
            self.answer(404, {"error": "not found"})

    def do_POST(self):
        point = self.path.removeprefix("/admin/crash/")
        if point in ("before-email", "after-email", "off"):
            state["crash"] = None if point == "off" else point
            log(f"crash switch: {point}")
            self.answer(200, {"pod": POD, "crashArmed": state["crash"]})
        else:
            self.answer(404, {"error": "use POST /admin/crash/before-email|after-email|off"})

    def log_message(self, *args):
        pass  # the probes would flood the log


# --------------------------------------------------------------------------------------------------------------------
# The consumer loop
# --------------------------------------------------------------------------------------------------------------------
def on_assign(_consumer, partitions):
    state["partitions"] = sorted(p.partition for p in partitions)
    log(f"partitions assigned: {state['partitions']}")


def on_revoke(_consumer, partitions):
    log(f"partitions revoked: {sorted(p.partition for p in partitions)}")
    state["partitions"] = []


def stop(signum, _frame):
    log(f"signal {signum}: finishing the current event, then leaving the group")
    state["running"] = False


def main():
    signal.signal(signal.SIGTERM, stop)  # "oc delete pod": a clean shutdown (Python as PID 1 needs an explicit handler)
    signal.signal(signal.SIGINT, stop)
    threading.Thread(target=ThreadingHTTPServer(("0.0.0.0", 8080), Http).serve_forever, daemon=True).start()

    log(f"{SERVICE} on {POD}: topic '{TOPIC}', group '{GROUP}', Kafka {BOOTSTRAP_SERVERS}, "
        f"email takes {EMAIL_SECONDS} s")
    consumer.subscribe([TOPIC], on_assign=on_assign, on_revoke=on_revoke)
    while state["running"]:
        msg = consumer.poll(1.0)
        state["last_poll"] = time.monotonic()
        if msg is None:
            continue
        if msg.error():
            log(f"Kafka error: {msg.error()}")
            continue
        handle(msg)
    consumer.close()  # leaves the group at once, so its partitions are reassigned without waiting for the timeout
    log("consumer closed")


if __name__ == "__main__":
    main()
