# Lab 4: events with Kafka on OpenShift: at-most-once and at-least-once

**Goal:** run a Kafka broker on OpenShift, publish a **`ProductOutOfStock`** event from order-service, consume it in a
new Python microservice, **producer-notifier**, and find out by experiment what *at-most-once* and *at-least-once*
delivery mean: on the consumer side (when is the offset committed?) and on the producer side (`acks`, retries).

**Prerequisites:** [Lab 2](../lab2-openshift.md) steps 0–3 (the webshop runs in your sandbox project), `oc` and
`curl`. Read the *Delivery and processing guarantees* part of the Kafka chapter.

**Run every command from the `cloud_lab/lab4` folder.** Everything new of this lab is here:

```
cloud_lab/lab4/
├── app/
│   ├── order-service/          the NEW VERSION of order-service (Lab 1-3 version: ../app/order-service)
│   └── producer-notifier/      the new microservice: app.py, requirements.txt, Dockerfile
├── openshift/
│   ├── 50-kafka.yaml           the Kafka broker: ConfigMap, PVC, Deployment, Service
│   └── 60-producer-notifier.yaml
└── lab4-kafka.md               this tutorial
```

What changes in the existing system:

| Service | Change |
| --- | --- |
| catalog-service, inventory-service, postgres | **none** |
| order-service | new code: publishes the `ProductOutOfStock` event (step 2); new environment variables in its Deployment |
| producer-notifier | **new** service (step 3) |
| kafka | **new** infrastructure component (step 1) |

```mermaid
flowchart LR
    client([curl]) -->|POST /orders| order[order-service]
    order -->|GET /products/id| catalog[catalog-service]
    order -->|POST /reservations| inventory[inventory-service]
    order -- "409 out of stock:<br>ProductOutOfStock" --> topic[["Kafka topic<br>product-out-of-stock<br>(3 partitions)"]]
    topic --> notifier[producer-notifier<br>consumer group producer-notifier]
    notifier -.->|"email (a log line)"| producer([producer of the product])
```

**The story.** A customer orders more than the stock. inventory-service refuses the reservation (409), order-service
answers `out of stock`, and publishes a `ProductOutOfStock` event. producer-notifier reads it and emails the producer
(manufacturer) of the product to deliver more. order-service does not know who reacts to the event, and it does not
wait for the email: the two services are decoupled in time and in knowledge.

---

## Step 0: the starting point

Log in (Lab 2, step 0) and check that the webshop is running. If you cleaned up after Lab 2, repeat its steps 1–3.

```bash
oc get pods                                  # postgres, catalog-service, inventory-service, order-service: Running
export ORDER=https://$(oc get route order-service -o jsonpath='{.spec.host}')
curl -s -X POST $ORDER/orders -H 'Content-Type: application/json' -d '{"customerId": 1, "productId": 3, "quantity": 5000000}'
# {"error": "out of stock", "productId": 3}   (HTTP 409)
```

This failed order is where the event will be born. Today nobody hears about it.

---

## Step 1: Kafka on OpenShift

```bash
oc apply -f openshift/50-kafka.yaml
oc get pods -l app=kafka -w                  # wait for 1/1 Running (30-60 s), then Ctrl+C
oc logs deploy/kafka | grep -E 'Formatting|started'
```

Read `openshift/50-kafka.yaml`:

| Object | Purpose |
| --- | --- |
| **ConfigMap** `kafka-config` | `server.properties`: one node in **KRaft** mode (`process.roles=broker,controller`, no ZooKeeper), the listener `kafka:9092` that the clients use, a replication factor of 1 for everything (there is only one broker) |
| **PersistentVolumeClaim** `kafka-data` | the log segments (the messages) and the committed offsets survive a restart of the Pod |
| **Deployment** `kafka` | formats the volume on the first start (`kafka-storage.sh format`), then starts the broker; `strategy: Recreate` |
| **Service** `kafka` | the bootstrap address of the clients: `kafka:9092` |

> **This is a lab setup.** One broker means no replication: if its volume is lost, the messages are lost. In
> production Kafka runs on OpenShift with an **operator** (Strimzi, or Red Hat's *Streams for Apache Kafka*): you
> describe a `Kafka` resource (3 brokers, `replication.factor=3`, `min.insync.replicas=2`) and the operator creates the
> StatefulSets, certificates and rolling upgrades. The sandbox does not let you install operators.

The Kafka command-line tools are inside the Kafka container. Define a small shell function to run them (works in
bash and zsh; repeat it in every new terminal):

```bash
kafka() { oc exec -i deploy/kafka -- /opt/kafka/bin/"$@"; }
```

Create the topic. It has **3 partitions**, so up to three consumers of one group can work in parallel:

```bash
kafka kafka-topics.sh --bootstrap-server localhost:9092 --create --topic product-out-of-stock \
      --partitions 3 --replication-factor 1
kafka kafka-topics.sh --bootstrap-server localhost:9092 --describe --topic product-out-of-stock
```

`auto.create.topics.enable=false` in the configuration: a producer that writes into a non-existing (e.g. mistyped) topic
gets an error instead of silently creating a new topic.

---

## Step 2: the changed order-service publishes `ProductOutOfStock`

order-service is the only existing service that changes. The new version is in `lab4/app/order-service`; compare it
with the one you deployed in Lab 2:

```bash
diff -ru ../app/order-service app/order-service
```

### 2.1 The changes in the code

| File | Change |
| --- | --- |
| `events.py` | **new**: the Kafka producer and the `publish_product_out_of_stock()` function |
| `app.py` | `import events`; the `409` (out of stock) branch of `place_order()` publishes the event |
| `requirements.txt` | new dependency: `confluent-kafka==2.6.1` (the Python wrapper of *librdkafka*, the C client of Kafka) |
| `Dockerfile` | copies `events.py` into the image: `COPY app.py events.py ui.py ./` |

The change in `place_order()` (`app.py`). Before, order-service only answered the customer:

```python
    if resp.status_code == 409:
        return jsonify(error="out of stock", productId=product_id), 409
```

Now it also publishes the event, and returns the id of the event in the answer:

```python
    if resp.status_code == 409:
        # tell the world (Lab 4): producer-notifier asks the producer of the product for more
        event_id = events.publish_product_out_of_stock(product, quantity)
        return jsonify(error="out of stock", productId=product_id, event=event_id), 409
```

`product` is the answer of catalog-service (`id`, `name`, `price`), which order-service has already read in step 1 of
`place_order()`; no new call is needed.

`events.py` in short (read the whole file):

```python
BOOTSTRAP_SERVERS = os.getenv("KAFKA_BOOTSTRAP_SERVERS", "")      # empty: Kafka is switched off
TOPIC = os.getenv("OUT_OF_STOCK_TOPIC", "product-out-of-stock")
GUARANTEE = os.getenv("DELIVERY_GUARANTEE", "at-least-once")      # producer settings, see step 5

if BOOTSTRAP_SERVERS:
    producer = Producer({"bootstrap.servers": BOOTSTRAP_SERVERS, ..., **PRODUCER_SETTINGS[GUARANTEE]})
    threading.Thread(target=serve_delivery_reports, daemon=True).start()   # producer.poll(1) in a loop

def publish_product_out_of_stock(product, requested_quantity):
    event = {"eventType": "ProductOutOfStock", "eventId": str(uuid.uuid4()), ...}
    producer.produce(TOPIC, key=str(product["id"]), value=json.dumps(event), on_delivery=on_delivery)
    return event["eventId"]
```

* `produce()` does **not** wait for the broker: it puts the message into the producer's in-memory buffer, and a
  background thread of librdkafka sends it. The customer's answer is not delayed, even if Kafka is slow or down.
* The fate of every message is reported later to `on_delivery()` (called from the thread that runs `producer.poll()`),
  which writes `[kafka] delivered ...` or `[kafka] LOST ...` into the log.
* Without `KAFKA_BOOTSTRAP_SERVERS` nothing is published and the answer has `"event": null`: the new image behaves like
  the old one, so it could be deployed before Kafka exists (*backward-compatible change*).

### 2.2 The event

The event is a JSON document:

```json
{
  "eventType": "ProductOutOfStock",
  "eventId": "6f0c1d5e-...",
  "occurredAt": "2026-12-10T10:15:02.123+00:00",
  "productId": 3,
  "productName": "Kubernetes mug",
  "unitPrice": 12.0,
  "requestedQuantity": 5000000,
  "source": "order-service-5c9f..."
}
```

* The **key** of the message is the product id: every event of the same product lands in the same partition, so their
  order is kept.
* The event carries **every parameter of the product** that the notifier needs (*event-carried state transfer*): the
  notifier never has to call catalog-service back.
* The **`eventId`** identifies the event. A consumer can recognise a redelivered event by it (step 4).

### 2.3 The changes in the deployment

**The image.** The BuildConfig `order-service` of Lab 2 builds from uploaded files, so building the new version only
means uploading the other folder. The new image goes into the same ImageStream, and the Deployment rolls it out (it
uses `order-service:latest` with `imagePullPolicy: Always`):

```bash
oc start-build order-service --from-dir=app/order-service --follow
oc rollout status deployment/order-service
curl -s -X POST $ORDER/orders -H 'Content-Type: application/json' -d '{"customerId": 1, "productId": 3, "quantity": 5000000}'
# {"error": "out of stock", "event": null, "productId": 3}   new code, Kafka still off
```

**The configuration.** Two new environment variables switch Kafka on. Changing the environment changes the Pod
template, so new Pods are rolled out again:

| Variable | Value | Meaning |
| --- | --- | --- |
| `KAFKA_BOOTSTRAP_SERVERS` | `kafka:9092` | where the producer finds the cluster (the Kafka Service of step 1) |
| `DELIVERY_GUARANTEE` | `at-least-once` | the producer settings (`acks`, retries), see step 5 |

```bash
oc set env deployment/order-service KAFKA_BOOTSTRAP_SERVERS=kafka:9092 DELIVERY_GUARANTEE=at-least-once
oc rollout status deployment/order-service
oc logs deploy/order-service | grep kafka    # [kafka] publishing to 'product-out-of-stock' ... at-least-once {...}
oc set env deployment/order-service --list   # all variables of the Deployment
```

> `oc set env` changes the Deployment in the cluster only. In a real project you would put the two variables into
> `openshift/30-order-service.yaml` (in Git) as well, otherwise the next `oc apply` of that file would remove them.

### 2.4 Try it

A helper function that places an order which can never be fulfilled (repeat it in every new terminal):

```bash
out_of_stock() {
  curl -s -X POST $ORDER/orders -H 'Content-Type: application/json' \
       -d "{\"customerId\": 1, \"productId\": ${1:-3}, \"quantity\": 5000000}"; echo
}
out_of_stock 3
out_of_stock 5
oc logs deploy/order-service | grep kafka    # [kafka] delivered ProductOutOfStock ... partition=1 offset=0
```

Lines starting with `%4|` or `%3|` in the log are warnings of librdkafka itself (e.g. `Coordinator load in progress:
retrying` right after Kafka started); the client retries on its own.

Now the answer contains the id of the event (`"event": "6f0c1d5e-..."`). Read the topic with the console consumer; it starts a new, temporary
consumer group each time, so it shows every message from the beginning:

```bash
kafka kafka-console-consumer.sh --bootstrap-server localhost:9092 --topic product-out-of-stock \
      --from-beginning --property print.key=true --property print.partition=true --timeout-ms 5000
```

Nobody is listening yet, yet nothing is lost: the messages are stored in the topic until the retention time (7 days by
default) expires. That is the difference between a log (Kafka) and a classic message queue that deletes a message once
it has been delivered.

---

## Step 3: the new microservice: producer-notifier

Read `app/producer-notifier/app.py`. It is a Kafka consumer in a loop (`consumer.poll()`), plus a tiny HTTP server for
the probes and the lab helpers. For each event it

1. "sends an email": waits `EMAIL_SECONDS` (3 s) and prints
   `email is sent to the product producer: productId=..., productName=..., unitPrice=..., ...`,
2. commits the offset **before or after** that, depending on `DELIVERY_GUARANTEE` (step 4).

Build and deploy it the same way as the other services:

```bash
oc new-build --name=producer-notifier --binary --strategy=docker
oc start-build producer-notifier --from-dir=app/producer-notifier --follow
oc set image-lookup producer-notifier
oc apply -f openshift/60-producer-notifier.yaml
oc rollout status deployment/producer-notifier
export NOTIFIER=https://$(oc get route producer-notifier -o jsonpath='{.spec.host}')
```

Watch its log in a **second terminal** (keep it open; if the container restarts, the stream ends: start it again):

```bash
oc logs -f deploy/producer-notifier
```

```
[at-least-once] producer-notifier on producer-notifier-7d8...: topic 'product-out-of-stock', group 'producer-notifier', ...
[at-least-once] partitions assigned: [0, 1, 2]
[at-least-once] received ProductOutOfStock 6f0c1d5e-... partition=1 offset=0
[at-least-once] email is sent to the product producer: productId=3, productName='Kubernetes mug', unitPrice=12.0, requestedQuantity=5000000, ...
[at-least-once] offset 1 committed for partition 1 (after processing)
```

The two events of step 2 are processed now: the group `producer-notifier` is new, and `auto.offset.reset=earliest`
makes a new group start at the oldest message. Place more orders (`out_of_stock 1`, `out_of_stock 4`) and watch them
arrive within a second.

The broker stores the **committed offset** of every consumer group for every partition: the position *after* the last
message the group has finished with. Look at it:

```bash
kafka kafka-consumer-groups.sh --bootstrap-server localhost:9092 --describe --group producer-notifier
```

```
GROUP             TOPIC                PARTITION  CURRENT-OFFSET  LOG-END-OFFSET  LAG  CONSUMER-ID  HOST  CLIENT-ID
producer-notifier product-out-of-stock 0          1               1               0    rdkafka-...  ...   producer-notifier-7d8...
producer-notifier product-out-of-stock 1          2               2               0    ...
producer-notifier product-out-of-stock 2          1               1               0    ...
```

`LAG` = `LOG-END-OFFSET` − `CURRENT-OFFSET`: how many messages are waiting for this group. A partition into which
nothing has been committed yet shows `-`.

**Try it:** stop the notifier, publish, and start it again:

```bash
oc scale deployment/producer-notifier --replicas=0
out_of_stock 2; out_of_stock 2; out_of_stock 3
kafka kafka-consumer-groups.sh --bootstrap-server localhost:9092 --describe --group producer-notifier   # LAG > 0
oc scale deployment/producer-notifier --replicas=1                  # it catches up: 3 emails
```

A **planned** stop loses nothing in either model: the consumer simply continues at the committed offset. The
guarantees differ only when something goes wrong **in the middle of** processing a message.

**Question 1.** order-service answered the customer before the email was sent, even while the notifier was not running.
Which property of messaging is this? What would happen with a synchronous REST call to the notifier?

---

## Step 4: the consumer side: at-most-once vs. at-least-once

Processing one message has two parts: the **side effect** (the email) and the **commit** (telling Kafka "done").
Kafka cannot do the two atomically, so their order decides what a crash between them does:

| `DELIVERY_GUARANTEE` | Order of the steps | A crash between them means |
| --- | --- | --- |
| `at-most-once` | **commit** → email | the message is already marked done, but the email was not sent: **lost** |
| `at-least-once` | email → **commit** | the email was sent, but Kafka redelivers the message after the restart: **duplicate** |

In the code (`handle()` in `app/producer-notifier/app.py`) the only difference is *where* `commit()` is called;
`enable.auto.commit` is `false`, so the offsets are committed only by our code, synchronously.

To crash at the worst moment, the notifier has a crash switch. It kills the process (`os._exit(1)`: no commit, no
clean shutdown, like `kill -9` or an out-of-memory kill) while processing the **next** event:

| Call | The next event crashes the process |
| --- | --- |
| `curl -s -X POST $NOTIFIER/admin/crash/before-email` | before the email is sent |
| `curl -s -X POST $NOTIFIER/admin/crash/after-email` | after the email is sent |

After the crash OpenShift restarts the container (**RESTARTS** grows); the new process has the switch off. Kafka notices
the dead consumer after `session.timeout.ms` (10 s), gives its partitions to the new one, and that continues at the
**committed** offset. Allow about 20–30 seconds for this.

Fill in this table during the experiments:

| | crash **before** the email | crash **after** the email |
| --- | --- | --- |
| at-least-once | experiment A: | experiment B: |
| at-most-once | experiment C: | experiment D: |

### Experiment A: at-least-once, crash before the email

```bash
curl -s -X POST $NOTIFIER/admin/crash/before-email
out_of_stock 1                               # note the event id
```

Terminal 2:

```
[at-least-once] received ProductOutOfStock 3b1e... partition=0 offset=2
[at-least-once] !!! simulated CRASH before email !!! (the process is killed, no commit, no clean shutdown)
```

```bash
oc get pods -l app=producer-notifier         # RESTARTS 1
oc logs -f deploy/producer-notifier          # the new process
```

```
[at-least-once] partitions assigned: [0, 1, 2]
[at-least-once] received ProductOutOfStock 3b1e... partition=0 offset=2      <- the same event again
[at-least-once] email is sent to the product producer: productId=1, ... eventId=3b1e...
[at-least-once] offset 3 committed for partition 0 (after processing)
```

The offset of the event was never committed, so Kafka delivered it again: **nothing is lost**.

### Experiment B: at-least-once, crash after the email

```bash
curl -s -X POST $NOTIFIER/admin/crash/after-email
out_of_stock 4
```

Collect every email of that event from the crashed and from the new process:

```bash
oc logs deploy/producer-notifier --previous | grep 'email is sent'   # the log of the crashed container
oc logs deploy/producer-notifier | grep 'email is sent'
```

The **same `eventId`** appears in both: the producer got **two emails**. The email was sent, but the commit after it
never happened, so the message was redelivered. This is the price of at-least-once.

### Experiment C: at-most-once, crash before the email

Switch the notifier to at-most-once. The change of the environment rolls out a new Pod (the old one shuts down
cleanly: it finishes the current event and leaves the group, see `stop()`):

```bash
oc set env deployment/producer-notifier DELIVERY_GUARANTEE=at-most-once
oc rollout status deployment/producer-notifier
curl -s $NOTIFIER/                           # "guarantee": "at-most-once"
```

Restart the log stream in terminal 2, then:

```bash
curl -s -X POST $NOTIFIER/admin/crash/before-email
out_of_stock 5
```

```
[at-most-once] received ProductOutOfStock 9a42... partition=2 offset=3
[at-most-once] offset 4 committed for partition 2 (before processing)
[at-most-once] !!! simulated CRASH before email !!! ...
```

After the restart the new process waits for new messages, and the event `9a42...` never shows up again:

```bash
oc logs deploy/producer-notifier | grep 9a42          # nothing
kafka kafka-consumer-groups.sh --bootstrap-server localhost:9092 --describe --group producer-notifier   # LAG 0
```

Kafka thinks everything is done (LAG 0), but the producer **never got the email**: the message is **lost**.

### Experiment D: at-most-once, crash after the email

```bash
curl -s -X POST $NOTIFIER/admin/crash/after-email
out_of_stock 2
```

The email is sent once, the offset had been committed before it: after the restart nothing is repeated. In this model
a message is never processed twice.

### Evaluate

| | crash **before** the email | crash **after** the email |
| --- | --- | --- |
| at-least-once | redelivered, email sent once | redelivered, **email sent twice** |
| at-most-once | **email never sent** | email sent once |

* **at-most-once:** never a duplicate, but messages can be lost. Acceptable where a lost message costs little and a
  duplicate costs more, e.g. metrics, sensor readings that are refreshed every second, or "someone is typing" signals.
* **at-least-once:** never lost, but duplicates are possible, so the consumer must be **idempotent** (processing the
  same message twice has the same effect as once). This is the usual choice, and Kafka's default.

**Question 2.** Our out-of-stock email: which model would you choose, and why? What is worse for the business here, a
lost email or a duplicate one?
**Question 3.** How would you make the notifier idempotent? (Hint: `eventId`. Where would you store the ids of the
processed events so that they survive a crash? Is there still a small window for a duplicate email?)
**Question 4.** In experiment C, `kafka-consumer-groups.sh` showed LAG 0. What does this tell you about monitoring a
consumer only by its lag?

---

## Step 5: the producer side: `acks`

The producer can lose a message too: before it reaches the broker, or when the broker loses it. Its settings are in
`PRODUCER_SETTINGS` in `app/order-service/events.py`:

| | `at-most-once` | `at-least-once` |
| --- | --- | --- |
| `acks` | `0`: do not wait for any answer from the broker ("fire and forget") | `all`: wait until every in-sync replica has the message |
| retries | `0` | until `message.timeout.ms` (2 min) |
| `enable.idempotence` | `false` | `true`: a retried send cannot create a duplicate in the topic |
| `message.timeout.ms` | 5 s, then the message is dropped | 120 s |

With one broker, `acks=all` means "the broker has written it". With 3 replicas and `min.insync.replicas=2` it would mean
"at least 2 brokers have it", so even a broker crash loses nothing.

Switch the notifier back to at-least-once (so only the producer can lose messages) and keep its log open in terminal 2.
Open the log of order-service in a **third terminal**:

```bash
oc set env deployment/producer-notifier DELIVERY_GUARANTEE=at-least-once
oc logs -f deploy/order-service | grep kafka                         # terminal 3
```

### Experiment E: at-most-once producer, the broker is down

```bash
oc set env deployment/order-service DELIVERY_GUARANTEE=at-most-once
oc rollout status deployment/order-service                           # then restart the log stream in terminal 3
out_of_stock 1                               # broker up: "sent, not confirmed (acks=0) ... partition=0"

oc scale deployment/kafka --replicas=0       # the broker goes down
out_of_stock 2; out_of_stock 3               # the customers still get their answer (409) at once
```

After 5 seconds terminal 3 shows
`[kafka] LOST ProductOutOfStock ...: KafkaError{code=_MSG_TIMED_OUT,val=-192,str="Local: Message timed out"}`. Start Kafka again:

```bash
oc scale deployment/kafka --replicas=1
oc get pods -l app=kafka -w                  # 1/1, then Ctrl+C
```

The two events never reach the topic, and the notifier never emails about products 2 and 3. Notice also the first
event: with `acks=0` the producer does not even know its offset; it only knows that the bytes left the process.

### Experiment F: at-least-once producer, the broker is down

```bash
oc set env deployment/order-service DELIVERY_GUARANTEE=at-least-once
oc rollout status deployment/order-service                           # restart the log stream in terminal 3
oc scale deployment/kafka --replicas=0
out_of_stock 2; out_of_stock 3               # still answered at once
# wait about 30 seconds, then
oc scale deployment/kafka --replicas=1
```

Nothing is reported while the broker is down: the producer keeps the messages in its memory and retries. When the
broker is back (within the 2 minutes), terminal 3 shows `delivered ... offset=...` and the notifier sends both emails.
The answers to the customers were never delayed: the HTTP request only puts the message into the producer's buffer.

**Question 5.** In experiment F, what happens to the two events if the order-service Pod crashes (or is redeployed)
while the broker is still down? Which pattern of the *Distributed transactions* chapter solves this?
(Hint: the order is saved in PostgreSQL, the event is sent to Kafka: a *dual write*.)
**Question 6.** Why must `acks=0` and `enable.idempotence=true` not be used together? (What does the idempotent
producer need from the broker?)

---

## Step 6: consumer groups and partitions

```bash
oc scale deployment/producer-notifier --replicas=2
kafka kafka-consumer-groups.sh --bootstrap-server localhost:9092 --describe --group producer-notifier
for p in 1 2 3 4 5 1 2 3; do out_of_stock $p; done
oc logs -l app=producer-notifier --prefix | grep 'email is sent'
```

The 3 partitions are shared by the 2 consumers (e.g. 2 + 1); every event is processed by **one** of them, and the
events of one product always by the same one (same key → same partition). Scale to **4**: one consumer gets no
partition at all (`partitions assigned: []`) and is idle. The number of partitions is the upper limit of parallelism
within a group.

A **second consumer group** gets every message again, independently (publish/subscribe). While the notifier group runs,
start an "audit" consumer in another terminal and place a few more orders:

```bash
kafka kafka-console-consumer.sh --bootstrap-server localhost:9092 --topic product-out-of-stock --group audit
```

Scale the notifier back to 1 replica.

---

## Step 7: exercises

1. Set `DELIVERY_GUARANTEE=auto` on the notifier (Kafka's default: `enable.auto.commit=true`, the client commits the
   offsets of the messages it has already *received* every 5 seconds, in the background). Repeat experiments A and B a
   few times. Which guarantee does it give? Does it depend on timing? (Compare `EMAIL_SECONDS` = 3 with the 5-second
   commit interval, then set `EMAIL_SECONDS=10`.)
2. Make the notifier idempotent (question 3): keep the processed `eventId`s in a table and skip an event that is already
   there. Repeat experiment B.
3. A "poison message": publish an event that the notifier cannot parse:
   `echo 'not json' | kafka kafka-console-producer.sh --bootstrap-server localhost:9092 --topic product-out-of-stock`.
   What happens with at-least-once? (Watch RESTARTS.) What is a *dead letter topic*, and how would it help?
4. Delete the Kafka Pod (`oc delete pod -l app=kafka`) while the notifier is idle. After the restart, does the notifier
   process the old messages again? Why not? (Where are the committed offsets stored?)

---

## Step 8: clean up

```bash
oc delete -f openshift/60-producer-notifier.yaml -f openshift/50-kafka.yaml
oc delete bc,is producer-notifier
oc set env deployment/order-service KAFKA_BOOTSTRAP_SERVERS- DELIVERY_GUARANTEE-
```

order-service keeps running the Lab 4 image; without `KAFKA_BOOTSTRAP_SERVERS` it behaves like the old one. To go back
to the Lab 2 image anyway: `oc start-build order-service --from-dir=../app/order-service --follow`.
To remove the whole webshop as well, follow step 8 of [Lab 2](../lab2-openshift.md).

---

## Summary

| Concept | Where you met it |
| --- | --- |
| Kafka in KRaft mode, broker, topic, partitions | step 1 |
| changing an existing service: new code, new image, new configuration, backward compatibility | step 2 |
| event, key, event-carried state transfer | step 2 |
| consumer group, committed offset, lag | step 3 |
| at-most-once vs. at-least-once on the consumer side (commit before / after processing) | step 4 |
| duplicates and idempotent consumers | step 4, exercise 2 |
| `acks`, retries, idempotent producer, dual write | step 5 |
| partitions as the unit of parallelism, publish/subscribe between groups | step 6 |
