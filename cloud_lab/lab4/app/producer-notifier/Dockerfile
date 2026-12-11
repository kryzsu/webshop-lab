# Small, OpenShift-friendly image for a Python Kafka consumer (the same base as the other services).
FROM mirror.gcr.io/library/python:3.12-slim

# No .pyc files (the file system may be read-only for a random user), logs go straight to stdout.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Dependencies first: this layer is cached as long as requirements.txt does not change.
# confluent-kafka is a wrapper of librdkafka, the C client of Kafka; the wheel already contains it.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py ./

# Never run as root. OpenShift ignores this number and uses a random UID (group 0), which also works.
USER 1001

# Only for the probes and the lab helpers: the service gets its work from Kafka, not from HTTP requests.
EXPOSE 8080

CMD ["python", "app.py"]
