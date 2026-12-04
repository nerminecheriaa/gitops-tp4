import os
import socket
import time

from flask import Flask, Response, g, jsonify, request
from prometheus_client import (CONTENT_TYPE_LATEST, Counter, Gauge, Histogram,
                               generate_latest)

app = Flask(__name__)

APP_VERSION = os.getenv("APP_VERSION", "dev")
APP_ENV = os.getenv("APP_ENV", "local")

# --- Métriques Prometheus ---
REQUESTS = Counter(
    "app_http_requests_total", "Nombre total de requêtes HTTP",
    ["method", "endpoint", "status"],
)
LATENCY = Histogram(
    "app_http_request_duration_seconds", "Latence des requêtes HTTP",
    ["endpoint"],
)
APP_INFO = Gauge("app_info", "Informations sur l'application", ["version", "env"])
APP_INFO.labels(version=APP_VERSION, env=APP_ENV).set(1)


@app.before_request
def start_timer():
    g.start = time.time()


@app.after_request
def record_metrics(response):
    if request.path != "/metrics":
        LATENCY.labels(endpoint=request.path).observe(time.time() - g.start)
        REQUESTS.labels(method=request.method, endpoint=request.path,
                        status=str(response.status_code)).inc()
    return response


@app.route("/")
def index():
    return jsonify(message="Hello from GitOps TP4",
                   version=APP_VERSION, env=APP_ENV,
                   pod=socket.gethostname())


@app.route("/health")
def health():
    return jsonify(status="ok")


@app.route("/error")
def error():
    # Endpoint volontairement en erreur pour simuler un taux d'erreurs 5xx
    return jsonify(error="simulated error"), 500


@app.route("/metrics")
def metrics():
    return Response(generate_latest(), mimetype=CONTENT_TYPE_LATEST)