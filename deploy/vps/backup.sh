#!/usr/bin/env bash
# Off-site backups of a Repody stack (deploy/vps/OPERATIONS.md, "Backups"): the single Postgres 19
# cluster (repody_core, keycloak, hatchet, optional bugsink), SeaweedFS documents, and Hatchet's
# encryption keys (hatchet-config), encrypted by restic into object storage (Cloudflare R2).
# Run it from the stack's directory, as deploy:
#
#   bash tools/backup.sh              back up now, then keep 7 daily, 4 weekly, 12 monthly
#   bash tools/backup.sh check        verify the repository and 5% of its data
#   bash tools/backup.sh restore-test restore the latest recovery set in isolation and verify
#                                     repody_core, keycloak, hatchet, and artifact SHA-256 hashes
#
# Its settings live outside the stack, in ~/.config/repody-backup.env (mode 600):
#   RESTIC_REPOSITORY=s3:https://<account>.r2.cloudflarestorage.com/repody-backups
#   RESTIC_PASSWORD=...
#   AWS_ACCESS_KEY_ID=... AWS_SECRET_ACCESS_KEY=...
#   HEALTHCHECK_URL=...         (optional: pinged on backup success / /fail)
#   HEALTHCHECK_CHECK_URL=...   (optional: pinged on check success / /fail)
#   HEALTHCHECK_RESTORE_URL=... (optional: pinged on restore-test success / /fail)
set -euo pipefail
umask 077

IMAGE="restic/restic:0.19.1@sha256:136600b6ff6843d61d355f7f71f460a166429f35de6fd11b568fece3c9a4d510"
# The restore test loads the dumps and serves the documents with the images the stack runs.
POSTGRES_IMAGE="postgres:19.0-alpine@sha256:5486f5ec5895b1865a92723024e364ed90d09f3def5380251a0523df50608baa"
SEAWEEDFS_IMAGE="chrislusf/seaweedfs:4.56@sha256:01e431db4f26c46be5c9a038e52931e7a067066b4d1fa3cbf08f720481f8466d"
VERIFY_SAMPLE=50
CONFIG="${HOME}/.config/repody-backup.env"
[[ -s "${CONFIG}" ]] || { echo "Create ${CONFIG} first (see the top of this script)." >&2; exit 1; }

# Read a single KEY=value entry from a dotenv file without executing it.
read_env_var() {
  local file="$1" key="$2" line=""
  [[ -r "${file}" ]] || return 0
  line="$(grep -m 1 -E "^${key}=" "${file}" 2>/dev/null | cut -d= -f2- || true)"
  line="${line%$'\r'}"
  if [[ "${line}" == \"*\" ]]; then
    line="${line#\"}"
    line="${line%\"}"
  elif [[ "${line}" == \'*\' ]]; then
    line="${line#\'}"
    line="${line%\'}"
  fi
  printf '%s' "${line}"
}

HEALTHCHECK_URL="$(read_env_var "${CONFIG}" HEALTHCHECK_URL)"
HEALTHCHECK_CHECK_URL="$(read_env_var "${CONFIG}" HEALTHCHECK_CHECK_URL)"
HEALTHCHECK_RESTORE_URL="$(read_env_var "${CONFIG}" HEALTHCHECK_RESTORE_URL)"
project="$(read_env_var .env COMPOSE_PROJECT_NAME)"
project="${project:-repody}"
release="$(read_env_var release.env REPODY_VERSION)"
s3_bucket="$(read_env_var .env IDP_S3_BUCKET)"
s3_bucket="${s3_bucket:-audit-documents}"
[[ "${s3_bucket}" =~ ^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$ ]] \
  || { echo "Invalid IDP_S3_BUCKET: ${s3_bucket}" >&2; exit 1; }

compose=(docker compose --env-file .env --env-file release.env)
work="$(mktemp -d "${HOME}/.repody-backup.XXXXXX")"
restore_db=
seaweed=
network=
cleanup() {
  local container
  for container in "${restore_db}" "${seaweed}"; do
    if [[ -n "${container}" ]]; then docker rm -f "${container}" > /dev/null 2>&1 || true; fi
  done
  if [[ -n "${network}" ]]; then docker network rm "${network}" > /dev/null 2>&1 || true; fi
  rm -rf "${work}" 2>/dev/null || {
    docker run --rm --entrypoint rm -v "${work}:/cleanup" "${POSTGRES_IMAGE}" -rf /cleanup/data > /dev/null 2>&1 || true
    rm -rf "${work}" || true
  }
}
trap cleanup EXIT
mkdir -p "${HOME}/.cache/restic"

restic() {
  docker run --rm -i --env-file "${CONFIG}" --hostname "${project}" --user "$(id -u):$(id -g)" \
    -e RESTIC_CACHE_DIR=/cache -v "${HOME}/.cache/restic:/cache" \
    -v "${project}_seaweedfs-data:/data/documents:ro" \
    -v "${work}:/data/dump" "${IMAGE}" "$@"
}

ping() {
  local url="$1" suffix="$2"
  [[ -z "${url}" ]] || curl -fsS -m 10 --retry 3 -o /dev/null "${url}${suffix}" || true
}

backup() {
  local started
  started="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  restic cat config > /dev/null 2>&1 || restic init || return
  # Dump the single Postgres 19 cluster first (documents are append-only).
  # --clean --if-exists lets DR restores overwrite an initialized cluster cleanly.
  "${compose[@]}" exec -T postgres pg_dumpall -U repody --clean --if-exists > "${work}/postgres.sql" || return
  chmod 600 "${work}/postgres.sql"
  [[ -s "${work}/postgres.sql" ]] || return
  # Hatchet's volume is root-owned mode 0600; stage a readable copy owned by the current user.
  mkdir -p "${work}/hatchet-config"
  docker run --rm --entrypoint sh \
    -v "${project}_hatchet-config:/src:ro" \
    -v "${work}/hatchet-config:/dst" \
    "${POSTGRES_IMAGE}" -c "cp -a /src/. /dst/ && chown -R $(id -u):$(id -g) /dst && chmod -R u+rX,go= /dst" || return
  find "${work}/hatchet-config" -type f -print -quit | grep -q . \
    || { echo "Hatchet keys volume is empty." >&2; return 1; }
  python3 - "${work}/manifest.json" "${project}" "${release}" "${started}" << 'PY' || return
import json
import sys
from datetime import UTC, datetime

path, project, release, started = sys.argv[1:]
payload = {
    "project": project,
    "release": release,
    "started_at": started,
    "completed_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "consistency": "single postgres dumped first, Hatchet keys staged, then single recovery-set snapshot with documents",
}
with open(path, "w", encoding="utf-8") as fh:
    json.dump(payload, fh, indent=2)
PY
  restic backup --tag recovery-set --host "${project}" /data/dump /data/documents > /dev/null || return
  restic forget --host "${project}" --tag recovery-set \
    --keep-daily 7 --keep-weekly 4 --keep-monthly 12 --prune || return
  echo "backed up ${project}: postgres, documents and Hatchet keys (recovery set ${started})"
}

check() {
  restic check --read-data-subset=5%
}

restore_user="repody_restore_$$"

read_manifest() {
  restic restore latest --host "${project}" --tag recovery-set --target /data/dump > /dev/null
  [[ -s "${work}/data/dump/manifest.json" ]] || { echo "No complete recovery set found." >&2; return 1; }
  cp "${work}/data/dump/manifest.json" "${work}/set.json"
}

manifest_field() {
  python3 -c '
import json
import sys

with open(sys.argv[1], encoding="utf-8") as fh:
    data = json.load(fh)
val = data.get(sys.argv[2], "")
if isinstance(val, bool):
    print("1" if val else "")
else:
    print(val or "")
' "${work}/set.json" "$1"
}

restore_cluster() {
  local tag="$1" image="$2" attempt err_log dump
  dump="${work}/data/dump/${tag}.sql"
  [[ -s "${dump}" ]] || { echo "The recovery set has no ${tag} dump." >&2; return 1; }
  restore_db="$(docker run -d --rm --network none -e POSTGRES_HOST_AUTH_METHOD=trust \
    -e POSTGRES_USER="${restore_user}" -e POSTGRES_DB=postgres "${image}")"
  for ((attempt=0; attempt<60; attempt++)); do
    if docker exec "${restore_db}" pg_isready -h 127.0.0.1 -U "${restore_user}" -d postgres >/dev/null 2>&1; then
      break
    fi
    sleep 1
  done
  if [[ "${attempt}" -eq 60 ]]; then
    echo "Postgres did not start for ${tag} restore." >&2
    return 1
  fi
  err_log="${work}/${tag}-restore.err"
  if ! docker exec -i "${restore_db}" psql -Xq -U "${restore_user}" -d postgres \
    -v ON_ERROR_STOP=1 < "${dump}" >/dev/null 2>"${err_log}"; then
    echo "Postgres rejected the ${tag} dump:" >&2
    tail -n 20 "${err_log}" >&2 || true
    return 1
  fi
}

restored_count() {
  local db_name="$1" sql="$2"
  docker exec "${restore_db}" psql -XAt -U "${restore_user}" -d "${db_name}" \
    -v ON_ERROR_STOP=1 -c "${sql}"
}

documents_to_verify() {
  local db_name="$1" sql="$2"
  docker exec "${restore_db}" psql -XAt -F $'\t' -U "${restore_user}" -d "${db_name}" \
    -v ON_ERROR_STOP=1 -c "${sql}"
}

verify_documents() {
  local list="$1" core_image
  [[ -s "${list}" ]] || { echo "documents verified: none referenced"; return 0; }
  core_image="$(read_env_var release.env REPODY_CORE_IMAGE)"
  [[ -n "${core_image}" ]] || { echo "release.env names no core image." >&2; return 1; }
  network="repody-restore-$$"
  docker network create --internal "${network}" > /dev/null
  seaweed="$(docker run -d --rm --user "$(id -u):$(id -g)" --network "${network}" --network-alias seaweedfs \
    -v "${work}/data/documents:/data" "${SEAWEEDFS_IMAGE}" server -dir=/data -s3 -s3.port=8333)"
  docker run --rm -i --network "${network}" -v "${list}:/restore/documents.tsv:ro" \
    --entrypoint python "${core_image}" - << 'PY'
import hashlib
import sys
import time
import boto3
from botocore.config import Config

s3 = boto3.client(
    "s3",
    endpoint_url="http://seaweedfs:8333",
    aws_access_key_id="restore",
    aws_secret_access_key="restore",
    region_name="us-east-1",
    config=Config(retries={"max_attempts": 2}, connect_timeout=5, read_timeout=30),
)
ready = False
for _ in range(60):
    try:
        s3.list_buckets()
        ready = True
        break
    except Exception:
        time.sleep(2)
if not ready:
    print("SeaweedFS S3 gateway did not become ready in time", file=sys.stderr)
    sys.exit(1)
with open("/restore/documents.tsv", encoding="utf-8") as fh:
    rows = [line.rstrip("\n").split("\t") for line in fh if line.strip()]
bad = []
for bucket, key, sha256, size in rows:
    try:
        body = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
    except Exception as exc:
        bad.append(f"missing {bucket}/{key} ({type(exc).__name__})")
        continue
    if sha256 and hashlib.sha256(body).hexdigest() != sha256.lower():
        bad.append(f"hash differs {bucket}/{key}")
    if size and len(body) != int(size):
        bad.append(f"size differs {bucket}/{key}")
print(f"documents verified: {len(rows) - len(bad)} of {len(rows)} read back intact")
for line in bad:
    print(line, file=sys.stderr)
sys.exit(1 if bad else 0)
PY
}

restore_test() {
  local began list completed set_release
  began="$(date +%s)"
  read_manifest
  completed="$(manifest_field completed_at)"
  set_release="$(manifest_field release)"
  echo "recovery set of ${completed} (release ${set_release:-unknown})"
  list="${work}/documents.tsv"
  : > "${list}"

  restore_cluster postgres "${POSTGRES_IMAGE}"
  local workflows cases pipelines audits users tenants
  workflows="$(restored_count repody_core 'select count(*) from workflows')"
  cases="$(restored_count repody_core 'select count(*) from cases')"
  pipelines="$(restored_count repody_core 'select count(*) from pipeline_runs')"
  audits="$(restored_count repody_core 'select count(*) from audit_events')"
  echo "repody_core restored: ${workflows} workflows, ${cases} cases, ${pipelines} pipelines, ${audits} audit events"

  users="$(restored_count keycloak "select count(*) from user_entity where realm_id = (select id from realm where name = 'repody')")"
  tenants="$(restored_count hatchet 'select count(*) from "Tenant"')"
  echo "keycloak restored: ${users} users in the repody realm; hatchet restored: ${tenants} tenants"
  if [[ "${users}" -le 0 || "${tenants}" -le 0 ]]; then
    echo "Restored Keycloak users (${users}) or Hatchet tenants (${tenants}) is empty." >&2
    return 1
  fi

  # Core's artifacts carry their SHA-256 and byte_size: read back and verify byte for byte.
  documents_to_verify repody_core "select coalesce(bucket, '${s3_bucket}'), storage_key,
    sha256, byte_size from artifacts order by created_at desc limit ${VERIFY_SAMPLE}" >> "${list}"

  local doc_count key_count elapsed
  doc_count="$(find "${work}/data/documents" -type f | wc -l)"
  echo "documents restored: ${doc_count} files"
  find "${work}/data/dump/hatchet-config" -type f -print -quit | grep -q . \
    || { echo "The recovery set's Hatchet keys are empty." >&2; return 1; }
  key_count="$(find "${work}/data/dump/hatchet-config" -type f | wc -l)"
  echo "hatchet keys restored: ${key_count} files"
  verify_documents "${list}"
  elapsed="$(( $(date +%s) - began ))"
  python3 -c 'import sys; from datetime import UTC, datetime
c = datetime.strptime(sys.argv[1], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
print(f"recovery point: {(datetime.now(UTC) - c).total_seconds() / 3600:.1f} h old; restore took {int(sys.argv[2])} s")' \
    "${completed}" "${elapsed}"
}

case "${1:-backup}" in
  backup)
    if backup; then
      ping "${HEALTHCHECK_URL}" ""
    else
      echo "ERROR: backup.sh backup failed" >&2
      ping "${HEALTHCHECK_URL}" "/fail"
      exit 1
    fi
    ;;
  check)
    if check; then
      ping "${HEALTHCHECK_CHECK_URL}" ""
    else
      echo "ERROR: backup.sh check failed" >&2
      ping "${HEALTHCHECK_CHECK_URL}" "/fail"
      exit 1
    fi
    ;;
  restore-test)
    if [[ "$#" -gt 1 ]]; then
      echo "usage: bash tools/backup.sh restore-test" >&2; exit 2
    fi
    if restore_test; then
      ping "${HEALTHCHECK_RESTORE_URL}" ""
    else
      echo "ERROR: backup.sh restore-test failed" >&2
      ping "${HEALTHCHECK_RESTORE_URL}" "/fail"
      exit 1
    fi
    ;;
  *) echo "usage: bash tools/backup.sh [backup|check|restore-test]" >&2; exit 2 ;;
esac
