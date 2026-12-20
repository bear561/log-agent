#!/usr/bin/env bash
# P6 MinIO 版本化配置：为日志/证据/报告对象存储开启版本化（幂等）
set -euo pipefail

MINIO_ENDPOINT="${MINIO_ENDPOINT:-http://localhost:9000}"
MINIO_ACCESS_KEY="${MINIO_ACCESS_KEY:-logagent}"
MINIO_SECRET_KEY="${MINIO_SECRET_KEY:-logagent-secret}"
MINIO_BUCKET="${MINIO_BUCKET:-logagent}"
MINIO_ALIAS="${MINIO_ALIAS:-logagent}"

mc alias set "$MINIO_ALIAS" "$MINIO_ENDPOINT" "$MINIO_ACCESS_KEY" "$MINIO_SECRET_KEY" >/dev/null
mc mb --ignore-existing "$MINIO_ALIAS/$MINIO_BUCKET" >/dev/null
mc version enable "$MINIO_ALIAS/$MINIO_BUCKET"
mc version info "$MINIO_ALIAS/$MINIO_BUCKET"
