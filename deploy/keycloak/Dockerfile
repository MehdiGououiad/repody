# syntax=docker/dockerfile:1
# Production Keycloak for Repody: an optimized build with the realm baked in.
# Keycloak's container guide (https://www.keycloak.org/server/containers): build once with
# `kc.sh build`, then run `start --optimized`. The realm's URLs, client secret and first admin are
# `${VAR}` placeholders read from the environment at import (https://www.keycloak.org/server/importExport);
# the import is skipped once the realm exists.
#   docker buildx bake keycloak --load      (see docker-bake.hcl)

FROM quay.io/keycloak/keycloak:26.8.2@sha256:b12c63c23040beff917078db3d32acfefae21383dc96362cd4b47dd7a9e3ec43 AS builder

# Build-time options: the database vendor and the health endpoints (management port 9000).
ENV KC_DB=postgres \
    KC_HEALTH_ENABLED=true

RUN /opt/keycloak/bin/kc.sh build

# Keycloak 26.8.2-4 predates RHSA-2026:110819. Retire this stage when the
# upstream image ships patched glibc. Upgrade its existing RPM database in
# place so scanners still see every package and DNF stays out of the runtime.
FROM registry.access.redhat.com/ubi9/ubi@sha256:b53a088876cc7b894a4facb45f9e9833bd13f33c017208932ad24d263314c7b9 AS patched
COPY --from=builder / /mnt/rootfs/
RUN dnf --installroot=/mnt/rootfs --releasever=9 --setopt=install_weak_deps=false --nodocs -y upgrade 'glibc*' && \
    dnf --installroot=/mnt/rootfs --releasever=9 clean all

FROM scratch
COPY --from=patched /mnt/rootfs/ /
ENV LANG=en_US.UTF-8 KC_RUN_IN_CONTAINER=true
EXPOSE 8080 8443 9000

COPY realm-repody.production.json /opt/keycloak/data/import/realm-repody.json

# The upstream image's unprivileged user, stated so the image never runs as root.
USER 1000

ENTRYPOINT ["/opt/keycloak/bin/kc.sh"]
CMD ["start", "--optimized", "--import-realm"]
