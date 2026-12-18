#!/usr/bin/env bash
# Crée les ressources AWS du contrat dans Floci. IDEMPOTENT : peut être relancé sans erreur.
# Exécuté par le service `init` (image amazon/aws-cli) avec AWS_ENDPOINT_URL=http://floci:4566.
set -euo pipefail

BUCKET_NAME="${BUCKET_NAME:-uploads}"
QUEUE_NAME="${QUEUE_NAME:-jobs}"
DLQ_NAME="${QUEUE_NAME}-dlq"
TABLE_NAME="${TABLE_NAME:-results}"

# En mode Swarm, les identifiants arrivent par Docker secrets (comme pour l'API et le worker)
[ -f /run/secrets/aws_access_key_id ] && AWS_ACCESS_KEY_ID="$(cat /run/secrets/aws_access_key_id)"
[ -f /run/secrets/aws_secret_access_key ] && AWS_SECRET_ACCESS_KEY="$(cat /run/secrets/aws_secret_access_key)"
export AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_PAGER=""

echo "==> Attente de Floci sur ${AWS_ENDPOINT_URL}"
for _ in $(seq 1 30); do
  aws s3api list-buckets >/dev/null 2>&1 && break
  sleep 2
done

# --- S3 : bucket des fichiers déposés ---------------------------------------
if aws s3api head-bucket --bucket "$BUCKET_NAME" >/dev/null 2>&1; then
  echo "==> Bucket ${BUCKET_NAME} déjà présent"
else
  aws s3api create-bucket --bucket "$BUCKET_NAME" >/dev/null
  echo "==> Bucket ${BUCKET_NAME} créé"
fi

# --- SQS : DLQ d'abord (la queue principale a besoin de son ARN) ------------
# create-queue sans attribut est idempotent : il renvoie la queue existante.
aws sqs create-queue --queue-name "$DLQ_NAME" >/dev/null
DLQ_URL=$(aws sqs get-queue-url --queue-name "$DLQ_NAME" --query QueueUrl --output text)
DLQ_ARN=$(aws sqs get-queue-attributes --queue-url "$DLQ_URL" \
  --attribute-names QueueArn --query Attributes.QueueArn --output text)
echo "==> DLQ ${DLQ_NAME} prête (${DLQ_ARN})"

aws sqs create-queue --queue-name "$QUEUE_NAME" >/dev/null
QUEUE_URL=$(aws sqs get-queue-url --queue-name "$QUEUE_NAME" --query QueueUrl --output text)

# RedrivePolicy = JSON encodé dans une chaîne JSON : on passe par un fichier pour les guillemets.
# set-queue-attributes (et pas create-queue --attributes) pour rester idempotent.
ATTRS=$(mktemp)
cat >"$ATTRS" <<EOF
{"RedrivePolicy": "{\"deadLetterTargetArn\":\"${DLQ_ARN}\",\"maxReceiveCount\":\"3\"}"}
EOF
aws sqs set-queue-attributes --queue-url "$QUEUE_URL" --attributes "file://${ATTRS}"
rm -f "$ATTRS"
echo "==> Queue ${QUEUE_NAME} prête, redrive vers ${DLQ_NAME} après 3 réceptions"

# --- DynamoDB : table des résultats ------------------------------------------
if aws dynamodb describe-table --table-name "$TABLE_NAME" >/dev/null 2>&1; then
  echo "==> Table ${TABLE_NAME} déjà présente"
else
  aws dynamodb create-table --table-name "$TABLE_NAME" \
    --attribute-definitions AttributeName=job_id,AttributeType=S \
    --key-schema AttributeName=job_id,KeyType=HASH \
    --billing-mode PAY_PER_REQUEST >/dev/null
  echo "==> Table ${TABLE_NAME} créée"
fi
aws dynamodb wait table-exists --table-name "$TABLE_NAME"

echo "==> Init terminée"docker compose up -d floci
