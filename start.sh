#!/bin/bash
set -e

eval $(aws configure export-credentials --profile default --format env)
export AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN

docker compose up -d "$@"

echo "Started. AWS credentials expire at: $AWS_CREDENTIAL_EXPIRATION"
