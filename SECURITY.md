# Security

## Reporting a vulnerability

Report vulnerabilities privately through GitHub: **Security → Report a vulnerability** on this
repository ([private vulnerability reporting](https://docs.github.com/code-security/security-advisories/guidance-on-reporting-and-writing-information-about-vulnerabilities/privately-reporting-a-security-vulnerability)).
Please do not open a public issue. Include the affected version or commit, the steps to
reproduce, and the impact you observed.

## Supported versions

| Version | Supported                          |
| ------- | ---------------------------------- |
| 2.x     | Yes                                |
| 1.x     | Security fixes only during cutover |
| 0.x     | No                                 |

## How the platform is protected

| Area                | What is in place                                                                                                                                                                                                   | Where                                                                                                              |
| ------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------ |
| Sign-in & BFF       | Stateless Better Auth + Keycloak 26 (OIDC + PKCE + refresh-token reuse window); encrypted HTTP-only cookies; synchronous auth-first `proxy.ts`; `Sec-Fetch-Site` + `Origin` CSRF checks in BFF                     | `lib/auth/`, `proxy.ts`, `app/api/core/[...path]/route.ts`                                                         |
| API access & RBAC   | Keycloak access tokens verified via JWKS (RS256, issuer, audience, `typ: Bearer`); fail-closed shared tenancy (`client-*` group required); fine-grained route permissions                                          | `packages/repody-common/src/repody_common/keycloak.py`, `services/core/src/repody_core/api/deps.py`                |
| Database isolation  | PostgreSQL 18 `FORCE ROW LEVEL SECURITY` on all tenant tables; least-privilege `repody_core_app` (`NOBYPASSRLS`) separated from `repody_core_migrator` DDL owner; append-only trigger on `audit_events`            | `services/core/alembic/versions/0014_audit_chains_rls_and_leases.py`, `services/core/src/repody_core/infra/uow.py` |
| Uploads & parsing   | FastAPI native `max_body_size`; bounded page/token budgets in IDP; isolated subprocess sandbox with `/proc/{pid}/statm` RSS watchdog, CPU timeout, bounded `zlib` decompression, and IPC byte caps in Fraud Shield | `services/core/src/repody_core/api/`, `services/idp/`, `services/fraud/src/repody_fraud/app/sandbox.py`            |
| Abuse & rate limits | Per-account hourly Fraud scan guard, per-account Hatchet `GROUP_ROUND_ROBIN` concurrency, and rate-limited access requests checked _before_ outbound Cloudflare Turnstile verification                             | `services/core/src/repody_core/app/`                                                                               |
| Secrets             | Pydantic `SecretStr` everywhere; zero secrets in process `argv` (stdin/env only for `psql` and `kcadm.sh`); runtime secrets from mode-600 `.env` (VPS) or External Secrets / Vault (K8s)                           | `services/*/src/*/settings.py`, `deploy/vps/compose.yaml`, `deploy/keycloak/setup-tester-client.sh`                |
| Containers          | Non-root users, `cap_drop: [ALL]`, `no-new-privileges:true`, `read_only: true`, digest-pinned base and service images                                                                                              | `services/*/Dockerfile`, `Dockerfile.web`, `deploy/vps/compose.yaml`, `deploy/helm/repody/`                        |
| Supply chain        | Locked `uv.lock` & `bun.lock`; keyless Sigstore cosign signatures + BuildKit SBOM/provenance; Trivy FS + image scans; CodeQL; SonarCloud; Dependabot; SHA-pinned GitHub Actions                                    | `.github/workflows/`, `.github/dependabot.yml`                                                                     |
| Audit & DR          | Per-account SHA-256 hash chains + daily `audit_checkpoints`; encrypted off-site `restic` backups with byte-for-byte SHA-256 `restore-test`                                                                         | `services/core/`, `deploy/vps/backup.sh`                                                                           |

The local Compose stack (`deploy/compose.local.yaml`) and dev Keycloak realm
(`deploy/keycloak/realm-repody.json`) are for local development only and must never be exposed to a
public network.
