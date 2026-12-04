#!/usr/bin/env bash
# Off-site backups of a stack (deploy/vps/README.md, "Backups"): every Postgres database
# (Repody, Keycloak, Hatchet, plus Core when modular staging runs), the uploaded documents
# (SeaweedFS) and Hatchet's encryption keys (hatchet-config), encrypted by restic into object
# storage (Cloudflare R2). Run it from the stack's directory, as deploy:
#
#   bash tools/backup.sh                        back up now, then keep 7 daily, 4 weekly, 12 monthly
#   bash tools/backup.sh check                  verify the repository and 5% of its data
#   bash tools/backup.sh restore-test           restore the latest recovery set in isolation and
#                                               check that its cases and documents match
#   bash tools/backup.sh restore-test --modules also restore the Core snapshot when offline
#
# A recovery set: one run's snapshots, bound by a manifest (tag "manifest") that names each
# snapshot id, the release and the time. The databases are dumped first, then the documents
# are copied; documents are only ever added, so every document a dump references is in the same
# set's documents snapshot. The manifest is written last: a set without one is incomplete.
#
# Its settings live outside the stack, in ~/.config/repody-backup.env (mode 600):
#   RESTIC_REPOSITORY=s3:https://<account>.r2.cloudflarestorage.com/repody-backups
#   RESTIC_PASSWORD=...           the encryption key: keep a copy off the server, or the
#                                 backups cannot be read after the server is gone
#   AWS_ACCESS_KEY_ID=... AWS_SECRET_ACCESS_KEY=...   an R2 token for that bucket only
#   HEALTHCHECK_URL=...           optional: pinged after a good backup, /fail after a bad one
# restic runs from its image (pinned below): nothing is installed on the server.
set -euo pipefail

IMAGE="restic/restic:0.19.1@sha256:136600b6ff6843d61d355f7f71f460a166429f35de6fd11b568fece3c9a4d510"
# The restore test loads the dumps and serves the documents with the images the stack runs.
POSTGRES_IMAGE="postgres:18.7-alpine@sha256:b6972e1115a4ff8eba5d7f7d19184926d1e16d7d1136ae1e1a7ebf286da0f015"
MODULE_POSTGRES_IMAGE="pgvector/pgvector:0.8.7-pg18-trixie@sha256:ab49524d18df7200b74ac9a475e1db6297fc1eb57da4c214c63d10ecc4b754fa"
SEAWEEDFS_IMAGE="chrislusf/seaweedfs:4.56@sha256:01e431db4f26c46be5c9a038e52931e7a067066b4d1fa3cbf08f720481f8466d"
# How many of the newest documents the restore test reads back and compares.
VERIFY_SAMPLE=50
CONFIG="${HOME}/.config/repody-backup.env"
[ -s "${CONFIG}" ] || { echo "Create ${CONFIG} first (see the top of this script)." >&2; exit 1; }
# shellcheck disable=SC1090
HEALTHCHECK_URL="$(. "${CONFIG}" && echo "${HEALTHCHECK_URL:-}")"

project="$(grep '^COMPOSE_PROJECT_NAME=' .env | cut -d= -f2- || true)"
project="${project:-repody}"
release="$(grep '^REPODY_VERSION=' release.env 2>/dev/null | cut -d= -f2- || true)"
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
  rm -rf "${work}"
}
trap cleanup EXIT
mkdir -p "${HOME}/.cache/restic"

# restic, with the stack's documents and Hatchet keys mounted read-only and the dump folder
# beside them.
restic() {
  docker run --rm -i --env-file "${CONFIG}" --hostname "${project}" --user "$(id -u):$(id -g)" \
    -e RESTIC_CACHE_DIR=/cache -v "${HOME}/.cache/restic:/cache" \
    -v "${project}_seaweedfs-data:/data/documents:ro" \
    -v "${project}_hatchet-config:/data/hatchet-config:ro" \
    -v "${work}:/data/dump" "${IMAGE}" "$@"
}

# Back up one path with one tag; prints the new snapshot's id.
snapshot() {
  local tag="$1" path="$2" summary
  summary="$(restic backup --json --tag "${tag}" --host "${project}" "${path}" | tail -n 1)"
  python3 -c 'import json, sys; print(json.loads(sys.argv[1])["snapshot_id"])' "${summary}"
}

ping() { [ -z "${HEALTHCHECK_URL}" ] || curl -fsS -m 10 --retry 3 -o /dev/null "${HEALTHCHECK_URL}$1" || true; }

backup() {
  local containers started postgres_id module_id="" documents_id keys_id
  containers="$(docker ps --format '{{.Names}}')" || return
  started="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  restic cat config > /dev/null 2>&1 || restic init || return
  # A dump that failed halfway must not become a snapshot: dump to a file first.
  "${compose[@]}" exec -T postgres pg_dumpall -U repody > "${work}/postgres.sql" || return
  [[ -s "${work}/postgres.sql" ]] || return
  postgres_id="$(snapshot postgres /data/dump/postgres.sql)" || return
  if [[ -f compose.modular-staging.yaml ]] && grep -qx "${project}-module-postgres-1" <<< "${containers}"; then
    local mod_compose=("${compose[@]}" -f compose.yaml -f compose.modular-staging.yaml)
    "${mod_compose[@]}" exec -T module-postgres pg_dumpall -U repody_modules > "${work}/module-postgres.sql" || return
    [[ -s "${work}/module-postgres.sql" ]] || return
    module_id="$(snapshot module-postgres /data/dump/module-postgres.sql)" || return
  fi
  # After the dumps: documents are only added, so this snapshot holds every one they reference.
  documents_id="$(snapshot documents /data/documents)" || return
  keys_id="$(snapshot hatchet-config /data/hatchet-config)" || return
  python3 - "${work}/manifest.json" "${project}" "${release}" "${started}" \
    "${postgres_id}" "${module_id}" "${documents_id}" "${keys_id}" << 'PY' || return
import json, sys
from datetime import UTC, datetime
path, project, release, started, postgres, module, documents, keys = sys.argv[1:]
snapshots = {"postgres": postgres, "documents": documents, "hatchet-config": keys}
if module:
    snapshots["module-postgres"] = module
json.dump(
    {
        "project": project,
        "release": release,
        "started_at": started,
        "completed_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "snapshots": snapshots,
        "consistency": "databases dumped first, then documents (append-only) and Hatchet keys",
    },
    open(path, "w"),
    indent=2,
)
PY
  snapshot manifest /data/dump/manifest.json > /dev/null || return
  restic forget --host "${project}" --group-by host,tags \
    --keep-daily 7 --keep-weekly 4 --keep-monthly 12 --prune || return
  echo "backed up ${project}: databases, documents and Hatchet keys (recovery set ${started})"
}

check() {
  restic check --read-data-subset=5%
}

restore_user="repody_restore_$$"

# The latest complete recovery set's manifest, restored into the work folder.
read_manifest() {
  restic restore latest --host "${project}" --tag manifest --target /data/dump > /dev/null
  [[ -s "${work}/data/dump/manifest.json" ]] || { echo "No complete recovery set found." >&2; return 1; }
  cp "${work}/data/dump/manifest.json" "${work}/set.json"
}

manifest_value() {
  python3 -c 'import json, sys; d = json.load(open(sys.argv[1])); print(d["snapshots"].get(sys.argv[2], ""))' \
    "${work}/set.json" "$1"
}

restore_cluster() {
  local tag="$1" image="$2" snapshot_id attempt err_log
  snapshot_id="$(manifest_value "${tag}")"
  [[ -n "${snapshot_id}" ]] || { echo "The recovery set has no ${tag} snapshot." >&2; return 1; }
  restic restore "${snapshot_id}" --target /data/dump > /dev/null
  local dump="${work}/data/dump/${tag}.sql"
  [[ -s "${dump}" ]]
  # A distinct bootstrap role allows restoring every original role from pg_dumpall.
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

# Rows "bucket<TAB>key<TAB>sha256<TAB>size" for documents the restored databases reference.
documents_to_verify() {
  local db_name="$1" sql="$2"
  docker exec "${restore_db}" psql -XAt -F $'\t' -U "${restore_user}" -d "${db_name}" \
    -v ON_ERROR_STOP=1 -c "${sql}"
}

# Serve the restored documents with SeaweedFS on an isolated network and read each listed
# object back: every one must exist, and a recorded hash and size must match.
verify_documents() {
  local list="$1" backend_image
  [[ -s "${list}" ]] || { echo "documents verified: none referenced"; return 0; }
  backend_image="$(grep '^REPODY_BACKEND_IMAGE=' release.env | cut -d= -f2-)"
  [[ -n "${backend_image}" ]] || { echo "release.env names no backend image." >&2; return 1; }
  network="repody-restore-$$"
  docker network create --internal "${network}" > /dev/null
  seaweed="$(docker run -d --rm --network "${network}" --network-alias seaweedfs \
    -v "${work}/data/documents:/data" "${SEAWEEDFS_IMAGE}" server -dir=/data -s3 -s3.port=8333)"
  docker run --rm -i --network "${network}" -v "${list}:/restore/documents.tsv:ro" \
    --entrypoint python "${backend_image}" - << 'PY'
import hashlib, sys, time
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
for _ in range(60):  # SeaweedFS takes a few seconds to load the restored volumes
    try:
        s3.list_buckets()
        break
    except Exception:
        time.sleep(2)
rows = [line.rstrip("\n").split("\t") for line in open("/restore/documents.tsv") if line.strip()]
bad = []
for bucket, key, sha256, size in rows:
    try:
        body = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
    except Exception as exc:
        bad.append(f"missing {bucket}/{key} ({type(exc).__name__})")
        continue
    if sha256 and hashlib.sha256(body).hexdigest() != sha256.lower():
        bad.append(f"hash differs {bucket}/{key}")
    elif size and len(body) != int(size):
        bad.append(f"size differs {bucket}/{key}")
print(f"documents verified: {len(rows) - len(bad)} of {len(rows)} read back intact")
for line in bad:
    print(line, file=sys.stderr)
sys.exit(1 if bad else 0)
PY
}

restore_test() {
  local mode="${1:-}" containers began list completed
  containers="$(docker ps --format '{{.Names}}')"
  began="$(date +%s)"
  read_manifest
  completed="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["completed_at"])' "${work}/set.json")"
  echo "recovery set of ${completed} (release $(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["release"] or "unknown")' "${work}/set.json"))"
  list="${work}/documents.tsv"
  : > "${list}"

  restore_cluster postgres "${POSTGRES_IMAGE}"
  local runs workflows users tenants
  runs="$(restored_count repody 'select count(*) from runs')"
  workflows="$(restored_count repody 'select count(*) from workflows')"
  echo "database restored: ${workflows} workflows, ${runs} runs"
  # The same dump holds the sign-ins (Keycloak) and the queue (Hatchet): a restore needs them too.
  users="$(restored_count keycloak "select count(*) from user_entity where realm_id = (select id from realm where name = 'repody')")"
  tenants="$(restored_count hatchet 'select count(*) from "Tenant"')"
  echo "keycloak restored: ${users} users in the repody realm; hatchet restored: ${tenants} tenants"
  [[ "${users}" -gt 0 && "${tenants}" -gt 0 ]]
  # IDP's documents (no recorded hash): each must exist in the documents snapshot.
  documents_to_verify repody "select 'audit-documents', storage_key, '', '' from run_documents
    order by id desc limit ${VERIFY_SAMPLE}" >> "${list}"

  if [[ "${mode}" = "--modules" ]] || [[ -n "$(manifest_value module-postgres)" ]] \
    || grep -qx "${project}-module-postgres-1" <<< "${containers}"; then
    docker rm -f "${restore_db}" >/dev/null
    restore_db=
    restore_cluster module-postgres "${MODULE_POSTGRES_IMAGE}"
    local cases pipelines
    cases="$(restored_count repody_core 'select count(*) from cases')"
    pipelines="$(restored_count repody_core 'select count(*) from pipeline_runs')"
    echo "modules restored: ${cases} cases, ${pipelines} pipelines"
    # Core's artifacts carry their hash and size: read back and compared byte for byte.
    documents_to_verify repody_core "select coalesce(bucket, 'audit-documents'), storage_key,
      sha256, byte_size from artifacts order by created_at desc limit ${VERIFY_SAMPLE}" >> "${list}"
  fi

  restic restore "$(manifest_value documents)" --target /data/dump > /dev/null
  echo "documents restored: $(find "${work}/data/documents" -type f | wc -l) files"
  restic restore "$(manifest_value hatchet-config)" --target /data/dump > /dev/null
  [[ -n "$(ls -A "${work}/data/hatchet-config" 2>/dev/null)" ]] \
    || { echo "The recovery set's Hatchet keys are empty." >&2; return 1; }
  echo "hatchet keys restored: $(find "${work}/data/hatchet-config" -type f | wc -l) files"
  verify_documents "${list}"
  python3 -c 'import sys; from datetime import UTC, datetime
c = datetime.strptime(sys.argv[1], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
print(f"recovery point: {(datetime.now(UTC) - c).total_seconds() / 3600:.1f} h old; restore took {int(sys.argv[2])} s")' \
    "${completed}" "$(( $(date +%s) - began ))"
}

case "${1:-backup}" in
  backup) if backup; then ping ""; else ping "/fail"; exit 1; fi ;;
  check) check ;;
  restore-test)
    if [[ "$#" -gt 2 ]] || { [[ "$#" -eq 2 ]] && [[ "$2" != "--modules" ]]; }; then
      echo "usage: bash tools/backup.sh restore-test [--modules]" >&2; exit 2
    fi
    restore_test "${2:-}"
    ;;
  *) echo "usage: bash tools/backup.sh [backup|check|restore-test [--modules]]" >&2; exit 2 ;;
esac
