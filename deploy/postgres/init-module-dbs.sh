#!/bin/sh
# Provisions isolated logical databases and least-privilege roles for the modular
# Repody platform on first initialization of an empty Postgres data volume:
#   - repody_core  (Core Spine: cases, pipelines, Four-Eyes approvals, audit chain)
#   - repody_idp   (IDP Agent: document extraction & validation workflows)
#   - repody_fraud (Fraud Shield: forensic analyses + pgvector fingerprint index)
#   - hatchet      (Hatchet Lite durable workflow engine)
#   - keycloak     (Optional Keycloak OIDC identity provider)
set -eu

create_role_and_db() {
  role="$1"
  password="$2"
  dbname="$3"

  psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
    --set=role="$role" --set=password="$password" --set=dbname="$dbname" <<'SQL'
SELECT format('CREATE ROLE %I LOGIN PASSWORD %L', :'role', :'password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'role')
\gexec
SELECT format('CREATE DATABASE %I OWNER %I', :'dbname', :'role')
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = :'dbname')
\gexec
SQL
}

create_role_and_db "repody_core"  "${REPODY_CORE_DB_PASSWORD:?REPODY_CORE_DB_PASSWORD must be set}"   "repody_core"
create_role_and_db "repody_idp"   "${REPODY_IDP_DB_PASSWORD:?REPODY_IDP_DB_PASSWORD must be set}"     "repody_idp"
create_role_and_db "repody_fraud" "${REPODY_FRAUD_DB_PASSWORD:?REPODY_FRAUD_DB_PASSWORD must be set}" "repody_fraud"
create_role_and_db "hatchet"      "${HATCHET_DB_PASSWORD:?HATCHET_DB_PASSWORD must be set}"           "hatchet"
create_role_and_db "keycloak"     "${KEYCLOAK_DB_PASSWORD:?KEYCLOAK_DB_PASSWORD must be set}"         "keycloak"

# Enable pgvector inside repody_fraud as superuser so repody_fraud Alembic migrations
# can create BIT(64) / vector fingerprint columns without needing superuser privileges.
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "repody_fraud" \
  -c "CREATE EXTENSION IF NOT EXISTS vector;"
