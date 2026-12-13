# Repody on a VPS (Docker Compose, Tailscale, Cloudflare Tunnel)

One VPS runs the Repody stack ([`compose.yaml`](compose.yaml)) with Docker Compose. NuExtract3 runs
on Modal ([deploy/modal/README.md](../modal/README.md)). **No inbound port is open:**

```
visitors ──HTTPS──▶ Cloudflare ──tunnel──▶ cloudflared ──▶ web :3000
                    (TLS, DDoS, Access)    (outbound only)  └─▶ keycloak :8080
GitHub Actions ──Tailscale SSH──▶ deploy@vps    (ephemeral tag:ci node, no stored key)
you ───────────Tailscale SSH──▶ deploy@vps
workers ──HTTPS──▶ Modal (NuExtract3 on vLLM)
```

| Hostname               | Tunnel route                                                                        | Public                     |
| ---------------------- | ----------------------------------------------------------------------------------- | -------------------------- |
| `app.example.com`      | `http://web:3000`: the UI, session BFF `/api/core/v1`, and public `/api/v1/healthz` | Yes                        |
| `auth.example.com`     | `http://keycloak:8080`, paths `realms/repody` and `resources` only                  | Yes                        |
| `kc-admin.example.com` | `http://keycloak:8080`, the admin console                                           | No, Cloudflare Access only |

The Core API, workers, Postgres, Hatchet and SeaweedFS have no route at all. Hatchet's dashboard
listens on the server's loopback only ([Hatchet](OPERATIONS.md#hatchet)).

**Deploys** come from [`.github/workflows/deploy.yml`](../../.github/workflows/deploy.yml):

- **Staging:** CI builds each `master` commit whose tests pass and deploys it to
  [staging](OPERATIONS.md#staging).
- **Production:** a release tag promotes that same build ([Releasing](OPERATIONS.md#releasing)).
- **By hand:** you can run it yourself with a version and a target.

It does the following:

1. Checks that all five images (`repody-core`, `repody-idp`, `repody-fraud`, `repody-web`,
   `repody-keycloak`) carry this repository's build signature from `master`, and pins
   the server to the digests it verified.
2. Joins your tailnet as an ephemeral `tag:ci` node, signing in with GitHub's OIDC token; no
   Tailscale secret is stored.
3. Sends `compose.yaml` over Tailscale SSH, stages `.next`, runs `core-migrate`, keeps the running
   release as `.prev`, and promotes `release.env` atomically.
4. Pulls with that run's short-lived token, then logs the server out of the registry.
5. Runs `docker compose up -d --wait`, then checks that the public app answers.
6. Runs the [smoke test](OPERATIONS.md#tools). Automatic deployments require a configured
   tester. A successful master staging run records the five image digests for promotion.

Secrets never leave the server.

## Where to go

| Need                                                     | Read                           |
| -------------------------------------------------------- | ------------------------------ |
| Set up a server and a stack (once)                       | [SETUP.md](SETUP.md)           |
| Release, staging, backups, logs, errors, troubleshooting | [OPERATIONS.md](OPERATIONS.md) |
