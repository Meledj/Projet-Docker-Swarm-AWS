"""API HTTP du pipeline : reçoit des fichiers, les dépose dans S3 et publie un job dans SQS.

Contrat : voir docs/CONTRAT.md (source de vérité partagée avec le worker).
"""

import json
import os
import uuid
from datetime import UTC, datetime
from decimal import Decimal

import boto3
from botocore.config import Config
from flask import Flask, Response, jsonify, request
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from werkzeug.utils import secure_filename

APP_VERSION = os.environ.get("APP_VERSION", "dev")
BUCKET_NAME = os.environ.get("BUCKET_NAME", "uploads")
QUEUE_NAME = os.environ.get("QUEUE_NAME", "jobs")
TABLE_NAME = os.environ.get("TABLE_NAME", "results")
SECRETS_DIR = os.environ.get("SECRETS_DIR", "/run/secrets")

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024  # 10 Mo max par fichier

# --- Métriques Prometheus -----------------------------------------------------
# Un Counter nommé "uploads" est exposé "uploads_total" (suffixe ajouté par le client).
UPLOADS = Counter("uploads", "Nombre total de fichiers reçus par l'API")
HTTP_REQUESTS = Counter(
    "http_requests", "Requêtes HTTP traitées", ["route", "code"]
)
UPLOAD_BYTES = Histogram(
    "upload_bytes",
    "Taille des fichiers reçus (octets)",
    buckets=(100, 1_000, 10_000, 100_000, 1_000_000, 5_000_000, 10_000_000),
)


def read_secret(name, env_var):
    """Lit un Docker secret (/run/secrets/<name>), sinon la variable d'environnement."""
    try:
        with open(os.path.join(SECRETS_DIR, name), encoding="utf-8") as f:
            return f.read().strip()
    except FileNotFoundError:
        return os.environ.get(env_var)


def aws(service, kind="client"):
    """Crée un client (ou une ressource) boto3 pointant vers Floci."""
    factory = boto3.client if kind == "client" else boto3.resource
    return factory(
        service,
        endpoint_url=os.environ.get("AWS_ENDPOINT_URL"),
        region_name=os.environ.get("AWS_DEFAULT_REGION", "us-east-1"),
        aws_access_key_id=read_secret("aws_access_key_id", "AWS_ACCESS_KEY_ID"),
        aws_secret_access_key=read_secret("aws_secret_access_key", "AWS_SECRET_ACCESS_KEY"),
        config=Config(connect_timeout=2, read_timeout=5, retries={"max_attempts": 2}),
    )


def to_json(item):
    """DynamoDB renvoie les nombres en Decimal : on les convertit en int."""
    return {k: int(v) if isinstance(v, Decimal) else v for k, v in item.items()}


@app.after_request
def count_requests(response):
    """Compte chaque requête par route et code HTTP (hook Prometheus)."""
    route = request.url_rule.rule if request.url_rule else "unknown"
    HTTP_REQUESTS.labels(route=route, code=str(response.status_code)).inc()
    return response


@app.get("/healthz")
def healthz():
    """Prêt uniquement si Floci (S3) est joignable : utilisé par le HEALTHCHECK."""
    try:
        aws("s3").head_bucket(Bucket=BUCKET_NAME)
    except Exception:
        return jsonify(status="error", version=APP_VERSION), 503
    return jsonify(status="ok", version=APP_VERSION), 200


@app.post("/upload")
def upload():
    file = request.files.get("file")
    if file is None or not file.filename:
        return jsonify(error="champ multipart 'file' manquant"), 400
    data = file.read()
    job_id = str(uuid.uuid4())
    filename = secure_filename(file.filename) or "fichier"
    key = f"{job_id}/{filename}"
    now = datetime.now(UTC).isoformat()

    # Ordre imposé par le contrat : le fichier et l'état PENDING existent AVANT que
    # le worker ne puisse recevoir le message (sinon il lirait une queue pointant
    # vers un objet/un item pas encore écrits).
    # 1. S3 : archiver le fichier sous <job_id>/<filename>.
    aws("s3").put_object(Bucket=BUCKET_NAME, Key=key, Body=data)
    # 2. DynamoDB : noter le dépôt comme PENDING.
    aws("dynamodb", "resource").Table(TABLE_NAME).put_item(
        Item={"job_id": job_id, "status": "PENDING", "filename": filename, "submitted_at": now}
    )
    # 3. SQS : publier le job pour le worker.
    sqs = aws("sqs")
    queue_url = sqs.get_queue_url(QueueName=QUEUE_NAME)["QueueUrl"]
    sqs.send_message(
        QueueUrl=queue_url,
        MessageBody=json.dumps({"job_id": job_id, "bucket": BUCKET_NAME, "key": key, "submitted_at": now}),
    )
    # 4. Métriques.
    UPLOADS.inc()
    UPLOAD_BYTES.observe(len(data))
    # 5. Réponse immédiate : le client suivra l'état via /status/<job_id>.
    return jsonify(job_id=job_id), 202


@app.get("/status/<job_id>")
def status(job_id):
    table = aws("dynamodb", "resource").Table(TABLE_NAME)
    item = table.get_item(Key={"job_id": job_id}).get("Item")
    if item is None:
        return jsonify(error="job_id inconnu"), 404
    return jsonify(to_json(item)), 200


@app.get("/metrics")
def metrics():
    return Response(generate_latest(), mimetype=CONTENT_TYPE_LATEST)
