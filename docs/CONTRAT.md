
# 📜 Contrat d'interface — v1

> Source de vérité partagée par l'API, le worker, la plateforme et la CI.
>
> Validé par : API ☑ · Worker ☑ · Plateforme ☑ · CI & Ops ☑

## Ressources AWS (Floci)

| Élément | Valeur |
|---|---|
| Endpoint (dans le réseau Docker) | `http://floci:4566` |
| Région | `us-east-1` |
| Bucket S3 | `uploads` |
| Queue SQS | `jobs` |
| Dead-letter queue | `jobs-dlq`, `maxReceiveCount=3` |
| Table DynamoDB | `results`, clé de partition `job_id` (S) |
| Clé S3 d'un fichier | `<job_id>/<filename>` |

## Message SQS (JSON, publié par l'API)

```json
{
  "job_id": "e3b0c442-...-uuid",
  "bucket": "uploads",
  "key": "<job_id>/<filename>",
  "submitted_at": "2026-12-18T09:00:00+00:00"
}
```

## Item DynamoDB (`results`)

| Attribut | Type | Écrit par | Remarque |
|---|---|---|---|
| `job_id` | S | API | clé de partition |
| `status` | S | API / Worker | `PENDING` → `DONE` ou `FAILED` |
| `filename` | S | API | nom d'origine nettoyé |
| `submitted_at` | S | API | horodatage ISO-8601 |
| `lines` | N | Worker | nombre de lignes |
| `words` | N | Worker | nombre de mots |
| `bytes` | N | Worker | taille en octets |
| `sha256` | S | Worker | empreinte du fichier |

## API HTTP (port 8000)

| Route | Requête | Réponses |
|---|---|---|
| `POST /upload` | multipart, champ `file` | `202 {"job_id"}` · `400` si `file` absent |
| `GET /status/<job_id>` | — | `200` item complet · `404` si inconnu |
| `GET /healthz` | — | `200 {"status":"ok","version"}` · `503` si Floci injoignable |
| `GET /metrics` | — | `200` format Prometheus |

## Gestion des erreurs du worker

| Cas | Décision |
|---|---|
| Succès | item `DONE` (stats + sha256), `delete_message` |
| Fichier S3 absent | `FAILED` (erreur définitive, pas de retry) |
| Message illisible | retenté puis **DLQ** après `maxReceiveCount=3` |

## Métriques Prometheus

| Service | Port | Métriques |
|---|---|---|
| API | 8000 | `uploads_total`, `http_requests_total{route,code}`, `upload_bytes` |
| Worker | 9100 | `jobs_processed_total`, `jobs_failed_total`, `job_processing_seconds` |

## Configuration commune

| Variable | Défaut |
|---|---|
| `AWS_ENDPOINT_URL` | `http://floci:4566` |
| `AWS_DEFAULT_REGION` | `us-east-1` |
| `BUCKET_NAME` | `uploads` |
| `QUEUE_NAME` | `jobs` |
| `TABLE_NAME` | `results` |
| `METRICS_PORT` (worker) | `9100` |

**Secrets** : Docker secrets `aws_access_key_id` et `aws_secret_access_key`, lus dans `/run/secrets/<nom>` ; repli sur la variable d'environnement si absent (en dev : `test`/`test`).