# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_deploy_manifests.py
@Time    : 2026-12-20
@Author  : Xiong Jie
@Desc    : P6 部署清单测试：K8s/Kustomize 结构、探针/资源/安全上下文、备份 Job 与 Dockerfile
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
K8S = ROOT / "deploy" / "k8s"


def _docs(subdir: str = "base") -> list[tuple[Path, dict[str, Any]]]:
    docs: list[tuple[Path, dict[str, Any]]] = []
    for path in sorted((K8S / subdir).rglob("*.yaml")):
        if path.name == "kustomization.yaml":
            continue
        for doc in yaml.safe_load_all(path.read_text(encoding="utf-8")):
            if isinstance(doc, dict):
                docs.append((path, doc))
    return docs


def _find(
    docs: list[tuple[Path, dict[str, Any]]], kind: str, name: str
) -> dict[str, Any]:
    return next(
        doc
        for _path, doc in docs
        if doc.get("kind") == kind and doc["metadata"]["name"] == name
    )


def _kustomization(relative: str) -> dict[str, Any]:
    return yaml.safe_load(
        (K8S / relative / "kustomization.yaml").read_text(encoding="utf-8")
    )


def _container(doc: dict[str, Any], name: str) -> dict[str, Any]:
    spec = doc["spec"]["template"]["spec"]
    return next(item for item in spec["containers"] if item["name"] == name)


def test_all_manifests_parse_and_have_identity():
    docs = _docs() + _docs("overlays/canary")
    for path, doc in docs:
        assert doc.get("apiVersion"), path
        assert doc.get("kind"), path
        assert doc["metadata"].get("name"), path
    kinds = {doc["kind"] for _path, doc in docs}
    assert {
        "Namespace",
        "ServiceAccount",
        "ConfigMap",
        "Secret",
        "StatefulSet",
        "Deployment",
        "Job",
        "CronJob",
        "PersistentVolumeClaim",
        "PodDisruptionBudget",
        "Ingress",
        "Service",
    } <= kinds

    base = _kustomization("base")
    assert base["namespace"] == "logagent"
    for resource in base["resources"]:
        assert (K8S / "base" / resource).is_file(), resource
    assert "images" not in base  # 由 overlays 指定仓库与 commit tag


def test_secret_is_placeholder_only_and_configmap_is_production_safe():
    docs = _docs()
    secret = _find(docs, "Secret", "logagent-secrets")
    string_data = secret["stringData"]
    assert string_data
    for key, value in string_data.items():
        assert isinstance(value, str)
        assert value.startswith("REPLACE_"), (key, value)
    assert {
        "LOGAGENT_DATABASE_URL",
        "LOGAGENT_REDIS_URL",
        "LOGAGENT_API_TOKEN",
        "LOGAGENT_LLM_API_KEY",
        "LOGAGENT_WEBHOOK_SECRET",
        "POSTGRES_PASSWORD",
        "REDIS_PASSWORD",
        "MINIO_ROOT_PASSWORD",
    } <= set(string_data)

    config = _find(docs, "ConfigMap", "logagent-config")
    data = config["data"]
    assert data["LOGAGENT_ENVIRONMENT"] == "prod"
    assert data["LOGAGENT_LOG_JSON"] == "true"
    assert data["LOGAGENT_FAKE_SOURCE_ENABLED"] == "false"
    assert data["LOGAGENT_CHECKPOINTER"] == "postgres"
    assert data["LOGAGENT_WORKER_MAX_JOBS"] == "10"
    assert data["LOGAGENT_API_GRACEFUL_SHUTDOWN_SECONDS"] == "30"
    assert data["LOGAGENT_REPO_CACHE_DIR"] == "/data/repos"


def test_api_deployment_probes_resources_security_and_rolling_update():
    docs = _docs()
    deployment = _find(docs, "Deployment", "logagent-api")
    assert deployment["spec"]["replicas"] == 2
    rolling = deployment["spec"]["strategy"]["rollingUpdate"]
    assert rolling == {"maxSurge": 1, "maxUnavailable": 0}
    spec = deployment["spec"]["template"]["spec"]
    assert spec["terminationGracePeriodSeconds"] == 60
    pod_security = spec["securityContext"]
    assert pod_security["runAsNonRoot"] is True
    assert pod_security["runAsUser"] == 10001
    container = _container(deployment, "api")
    assert container["image"].startswith("logagent:")
    paths = {
        probe["httpGet"]["path"]
        for probe in (
            container["startupProbe"],
            container["readinessProbe"],
            container["livenessProbe"],
        )
    }
    assert paths == {"/healthz", "/readyz"}
    assert container["readinessProbe"]["httpGet"]["path"] == "/readyz"
    assert container["livenessProbe"]["httpGet"]["path"] == "/healthz"
    assert container["resources"]["requests"]["cpu"] == "250m"
    assert container["resources"]["limits"]["memory"] == "1Gi"
    security = container["securityContext"]
    assert security["readOnlyRootFilesystem"] is True
    assert security["allowPrivilegeEscalation"] is False
    assert security["capabilities"]["drop"] == ["ALL"]
    assert container["lifecycle"]["preStop"]["exec"]["command"]
    sources = container["envFrom"]
    assert any("configMapRef" in item for item in sources)
    assert any("secretRef" in item for item in sources)
    mounts = {item["mountPath"] for item in container["volumeMounts"]}
    assert "/tmp" in mounts and "/data" in mounts


def test_worker_deployment_command_probes_and_graceful_shutdown():
    docs = _docs()
    deployment = _find(docs, "Deployment", "logagent-worker")
    assert deployment["spec"]["replicas"] == 2
    assert (
        deployment["spec"]["strategy"]["rollingUpdate"]["maxUnavailable"]
        == 0
    )
    spec = deployment["spec"]["template"]["spec"]
    assert spec["terminationGracePeriodSeconds"] == 120
    container = _container(deployment, "worker")
    assert container["command"] == [
        "arq",
        "logagent.worker.main.WorkerSettings",
    ]
    for probe_name in ("startupProbe", "readinessProbe", "livenessProbe"):
        command = " ".join(container[probe_name]["exec"]["command"])
        assert "arq" in command and "/proc/1/cmdline" in command
    assert container["resources"]["requests"]["memory"] == "1Gi"
    assert container["resources"]["limits"]["cpu"] == "2"
    assert container["securityContext"]["readOnlyRootFilesystem"] is True


def test_migration_job_backup_cronjob_and_minio_init():
    docs = _docs()
    migrate = _find(docs, "Job", "logagent-migrate")
    assert migrate["spec"]["backoffLimit"] == 2
    template_spec = migrate["spec"]["template"]["spec"]
    assert template_spec["restartPolicy"] == "Never"
    migrate_container = _container(migrate, "migrate")
    assert migrate_container["command"] == ["alembic", "upgrade", "head"]
    assert migrate_container["securityContext"]["readOnlyRootFilesystem"] is True

    cron = _find(docs, "CronJob", "logagent-postgres-backup")
    assert cron["spec"]["schedule"] == "15 2 * * *"
    assert cron["spec"]["concurrencyPolicy"] == "Forbid"
    job_template = cron["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    backup = job_template["containers"][0]
    assert backup["command"][:3] == [
        "python",
        "scripts/backup_postgres.py",
        "--backup-dir",
    ]
    assert "/backups" in backup["command"]
    assert job_template["volumes"][0]["persistentVolumeClaim"]["claimName"] == (
        "logagent-backups"
    )
    pvc = _find(docs, "PersistentVolumeClaim", "logagent-backups")
    assert pvc["spec"]["resources"]["requests"]["storage"] == "20Gi"

    minio_init = _find(docs, "Job", "logagent-minio-init")
    init_args = " ".join(_container(minio_init, "mc")["args"])
    assert "mc version enable" in init_args
    assert "mc mb --ignore-existing" in init_args


def test_statefulsets_probes_persistence_and_services():
    docs = _docs()
    postgres = _find(docs, "StatefulSet", "logagent-postgres")
    assert postgres["spec"]["template"]["spec"]["containers"][0]["image"].startswith(
        "pgvector/pgvector:pg16"
    )
    assert postgres["spec"]["volumeClaimTemplates"][0]["spec"]["resources"][
        "requests"
    ]["storage"] == "20Gi"
    pg = postgres["spec"]["template"]["spec"]["containers"][0]
    assert "pg_isready" in " ".join(pg["readinessProbe"]["exec"]["command"])

    redis = _find(docs, "StatefulSet", "logagent-redis")
    redis_container = redis["spec"]["template"]["spec"]["containers"][0]
    assert "--requirepass" in " ".join(redis_container["args"])
    assert "PONG" in " ".join(
        redis_container["readinessProbe"]["exec"]["command"]
    )

    minio = _find(docs, "StatefulSet", "logagent-minio")
    minio_container = minio["spec"]["template"]["spec"]["containers"][0]
    assert minio_container["args"][:2] == ["server", "/data"]
    assert minio_container["readinessProbe"]["httpGet"]["path"] == (
        "/minio/health/live"
    )

    service = _find(docs, "Service", "logagent-api")
    assert service["spec"]["selector"] == {"app": "logagent-api"}
    assert service["spec"]["ports"][0]["targetPort"] == "http"
    for name in ("logagent-postgres", "logagent-redis", "logagent-minio"):
        assert _find(docs, "Service", name)


def test_pdb_ingress_and_canary_workload():
    docs = _docs()
    for name in ("logagent-api", "logagent-worker"):
        pdb = _find(docs, "PodDisruptionBudget", name)
        assert pdb["spec"]["minAvailable"] == 1
        assert pdb["spec"]["selector"]["matchLabels"] == {"app": name}

    ingress = _find(docs, "Ingress", "logagent")
    rule = ingress["spec"]["rules"][0]
    backend = rule["http"]["paths"][0]["backend"]["service"]
    assert backend["name"] == "logagent-api"
    assert ingress["spec"]["tls"][0]["secretName"] == "logagent-tls"

    canary_docs = _docs("overlays/canary")
    canary = _find(canary_docs, "Deployment", "logagent-api-canary")
    assert canary["spec"]["replicas"] == 1
    assert _container(canary, "api")["image"] == (
        "logagent-canary:REPLACE_WITH_CANARY_SHA"
    )
    canary_service = _find(canary_docs, "Service", "logagent-api-canary")
    assert canary_service["spec"]["selector"] == {
        "app": "logagent-api-canary"
    }


def test_overlays_for_staging_prod_and_canary():
    staging = _kustomization("overlays/staging")
    prod = _kustomization("overlays/prod")
    canary = _kustomization("overlays/canary")
    assert staging["resources"] == ["../../base"]
    assert prod["resources"] == ["../../base"]
    assert staging["images"][0]["newTag"] == "REPLACE_WITH_STAGING_SHA"
    assert prod["images"][0]["newTag"] == "REPLACE_WITH_PROD_SHA"
    assert {item["name"]: item["count"] for item in staging["replicas"]} == {
        "logagent-api": 1,
        "logagent-worker": 1,
    }
    assert {item["name"]: item["count"] for item in prod["replicas"]} == {
        "logagent-api": 3,
        "logagent-worker": 2,
    }
    assert "staging" in staging["patches"][0]["patch"]
    assert "value: prod" in prod["patches"][0]["patch"]
    assert canary["resources"] == ["../prod", "canary.yaml"]
    assert canary["images"] == [
        {
            "name": "logagent-canary",
            "newName": "registry.example.com/logagent",
            "newTag": "REPLACE_WITH_CANARY_SHA",
        }
    ]


def test_dockerfile_and_dockerignore_are_production_hardened():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "FROM python:3.11-slim AS builder" in dockerfile
    assert "FROM python:3.11-slim AS runtime" in dockerfile
    assert "uv sync --frozen --no-dev" in dockerfile
    assert "useradd --uid 10001" in dockerfile
    assert "USER 10001" in dockerfile
    assert "postgresql-client" in dockerfile
    assert "git" in dockerfile
    assert "HEALTHCHECK" in dockerfile
    assert "--timeout-graceful-shutdown" in dockerfile
    assert "COPY . ." not in dockerfile
    assert ".env" not in dockerfile.split("CMD", 1)[0]

    ignore = (ROOT / ".dockerignore").read_text(encoding="utf-8")
    for line in (".git", ".env", ".venv", "tests/", "data/", "deploy/"):
        assert line in ignore
