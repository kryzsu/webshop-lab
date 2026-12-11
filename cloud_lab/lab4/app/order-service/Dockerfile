# Small, OpenShift-friendly image for a Python web service.
# The official python:3.12-slim image from Docker Hub, pulled through Google's public mirror: many students building on
# the same shared cluster would quickly hit Docker Hub's anonymous pull limit ("toomanyrequests").
FROM mirror.gcr.io/library/python:3.12-slim

# No .pyc files (the file system may be read-only for a random user), logs go straight to stdout.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Dependencies first: this layer is cached as long as requirements.txt does not change.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py events.py ui.py ./

# Never run as root. OpenShift ignores this number and uses a random UID (group 0), which also works,
# because the application never writes into its own directory.
USER 1001

EXPOSE 8080

# One worker process (the in-memory health switches are shared by every request of the Pod) with 8 threads, so that a
# probe request finds a free thread even when the CPU-heavy requests keep the others busy.
CMD ["gunicorn", "--bind", "0.0.0.0:8080", "--workers", "1", "--threads", "8", \
     "--access-logfile", "-", "app:app"]
