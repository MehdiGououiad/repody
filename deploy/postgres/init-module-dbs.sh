#!/bin/sh
# Provisions isolated logical databases and least-privilege roles on first initialization of an
# empty Postgres 19 data volume:
#   - repody_core_migrator (DDL owner of repody_core, runs Alembic migrations)
#   - repody_core_app      (DML-only runtime role with NOBYPASSRLS for FORCE ROW LEVEL SECURITY)
#   - hatchet              (Hatchet Lite durable workflow engine)
#   - keycloak             (Keycloak OIDC identity provider)
set -eu

: "${REPODY_CORE_MIGRATOR_PASSWORD:?REPODY_CORE_MIGRATOR_PASSWORD must be set}"
: "${REPODY_CORE_APP_PASSWORD:?REPODY_CORE_APP_PASSWORD must be set}"
: "${HATCHET_DB_PASSWORD:?HATCHET_DB_PASSWORD must be set}"
: "${KEYCLOAK_DB_PASSWORD:?KEYCLOAK_DB_PASSWORD must be set}"

# Load passwords inside psql via \getenv so secrets never appear in process argv.
create_role_and_db() {
  role="$1"
  password_var="$2"
  dbname="$3"

  psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
    --set=role="$role" --set=dbname="$dbname" <<SQL
\\getenv password ${password_var}
SELECT format('CREATE ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD %L', :'role', :'password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'role')
\\gexec
SELECT format('CREATE DATABASE %I OWNER %I', :'dbname', :'role')
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = :'dbname')
\\gexec
SQL
}

create_role_and_db "repody_core_migrator" "REPODY_CORE_MIGRATOR_PASSWORD" "repody_core"
create_role_and_db "hatchet"              "HATCHET_DB_PASSWORD"           "hatchet"
create_role_and_db "keycloak"             "KEYCLOAK_DB_PASSWORD"          "keycloak"

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'SQL'
CREATE EXTENSION IF NOT EXISTS pg_stat_statements;
SQL

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "repody_core" <<'SQL'
\getenv app_password REPODY_CORE_APP_PASSWORD
SELECT format('CREATE ROLE repody_core_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD %L', :'app_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'repody_core_app')
\gexec
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT CONNECT ON DATABASE repody_core TO repody_core_app;
GRANT USAGE ON SCHEMA public TO repody_core_app;
ALTER DEFAULT PRIVILEGES FOR ROLE repody_core_migrator IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO repody_core_app;
ALTER DEFAULT PRIVILEGES FOR ROLE repody_core_migrator IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO repody_core_app;
ALTER DEFAULT PRIVILEGES FOR ROLE repody_core_migrator IN SCHEMA public
  GRANT EXECUTE ON FUNCTIONS TO repody_core_app;
CREATE EXTENSION IF NOT EXISTS pg_stat_statements;
SQL
