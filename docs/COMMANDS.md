# Commands

Every command runs from the repository root. CI's `deploy:check` fails when a `bun run`
command named in a doc, a script or a Compose file does not exist.

## Local platform

Guide: [LOCAL.md](./LOCAL.md).

| Command                   | What it does                                                                 |
| ------------------------- | ---------------------------------------------------------------------------- |
| `bun run platform setup`  | Once: write the env files and build the images                               |
| `bun run platform`        | Check the machine, build the images, start the stack and the host model      |
| `bun run platform dev`    | Core API reloading in its container; web app on the host, reloading on edits |
| `bun run platform doctor` | Check Node, Bun, Docker, llama-server, the GGUF files, env files and ports   |
| `bun run platform status` | Health of each service                                                       |
| `bun run platform logs`   | Follow the API, web and worker logs                                          |
| `bun run platform stop`   | Stop the host model and every container                                      |
| `bun run platform help`   | Commands and options (`--no-nuextract`, `--platform-only`, `--no-build`)     |
| `bun run doctor`          | Check Node and Bun only                                                      |
| `bun run ui`              | The web app alone (`next dev`), with an API already running                  |
| `bun run db:migrate`      | Apply Core Spine Alembic migrations                                          |

## The local model (llama-server)

Guide: [deploy/llamacpp/README.md](../deploy/llamacpp/README.md). `bun run platform` starts and
stops it for you.

| Command                     | What it does                                  |
| --------------------------- | --------------------------------------------- |
| `bun run llamacpp:download` | Download the NuExtract3 GGUF files (`hf` CLI) |
| `bun run llamacpp:serve`    | Start llama-server on `:8081`                 |
| `bun run llamacpp:verify`   | Check it answers                              |
| `bun run llamacpp:stop`     | Stop it                                       |

## Before you push

Which tool owns which rule: [CODE-QUALITY.md](./CODE-QUALITY.md).

| Command                                    | What it does                                                                           |
| ------------------------------------------ | -------------------------------------------------------------------------------------- |
| `bun run verify`                           | Lint, format, types and dead code, both languages (what CI checks)                     |
| `bun run review:check`                     | `verify`, all Python service tests and the deploy checks                               |
| `bun lint` / `bun run lint:py`             | oxlint and oxfmt / ruff and import-linter                                              |
| `bun run lint:fix` / `bun run lint:py:fix` | Apply the safe fixes                                                                   |
| `bun run format`                           | Reformat everything (oxfmt and ruff); `bun fmt` is the frontend part                   |
| `bun check` / `bun run typecheck:py`       | TypeScript (`tsc --noEmit`) / pyright                                                  |
| `bun run deadcode`                         | Unused files, exports and dependencies (knip)                                          |
| `bun run architecture:check`               | Import layers for `repody-rules`, Core Spine, IDP and Fraud Shield (import-linter)     |
| `bun run lint:services`                    | ruff + import-linter for `repody-common`, `repody-rules`, Core, IDP, Fraud, benchmarks |
| `bun run typecheck:services`               | pyright for `repody-common`, `repody-rules`, Core, IDP, Fraud, benchmarks              |
| `bun run codegen:core`                     | Regenerate Core's OpenAPI document, catalog and web client (ADR 016)                   |

Which one for which change:

| Change type                           | Command                                                                                  |
| ------------------------------------- | ---------------------------------------------------------------------------------------- |
| Anything, before pushing              | `bun run verify`                                                                         |
| Python services, rules & packages     | `bun run test:services`                                                                  |
| Architecture dependency rules         | `bun run architecture:check` (import-linter contracts across `packages/*`, `services/*`) |
| Frontend code                         | `bun lint`, `bun check` and `bun test`                                                   |
| Unused files, exports or dependencies | `bun run deadcode`                                                                       |
| API contract changes                  | `bun run codegen:core` then `bun check`                                                  |
| Helm, Compose or images               | `bun run deploy:check`                                                                   |

In a OneDrive folder, `knip` can report false positives: OneDrive turns folders into reparse
points that its file walker skips.

## Tests

Details: [DEVELOPMENT.md](./DEVELOPMENT.md#tests).

| Command                  | What it runs                                                   |
| ------------------------ | -------------------------------------------------------------- |
| `bun test`               | Frontend unit tests                                            |
| `bun run test:services`  | `repody-common`, `repody-rules`, Core, Fraud, IDP & benchmarks |
| `bun run test:e2e`       | Every Playwright spec against `bun run platform`               |
| `bun run test:e2e:smoke` | Playwright: sign-in and navigation                             |
| `bun run test:platform`  | Playwright against a Compose stack (CI runs it in `platform`)  |

## Images, deploy and security

| Command                                       | What it does                                                              |
| --------------------------------------------- | ------------------------------------------------------------------------- |
| `bun run images:build`                        | Build the images locally (`docker buildx bake -f docker-bake.hcl --load`) |
| `bun run images:release`                      | Build and push them (`REPODY_IMAGE_REGISTRY` and `REPODY_IMAGE_TAG`)      |
| `bun run deploy:check`                        | helm lint, kubeconform, Compose config, bake, the command checker         |
| `bun run helm:lint` / `bun run helm:template` | The Helm chart alone                                                      |
| `bun run security:scan`                       | Trivy on the repository (dependencies, secrets, misconfiguration)         |

The hosted demo is deployed by each merge to `master`, not by a command:
[deploy/vps/OPERATIONS.md](../deploy/vps/OPERATIONS.md#releasing).

## The marketing site

A separate Next.js static-export project in `site/` with its own lockfile.

| Command                     | What it does                           |
| --------------------------- | -------------------------------------- |
| `bun install --cwd site`    | Once                                   |
| `bun run --cwd site dev`    | Preview on http://localhost:3200       |
| `bun run --cwd site build`  | Build                                  |
| `bun run --cwd site deploy` | Build and deploy by hand with Wrangler |

Pushes to `master` that touch `site/` deploy it through Cloudflare Workers Builds (Worker
`repody-site`); `.github/workflows/site.yml` checks the build.
