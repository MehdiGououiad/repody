# Repody images - Docker Buildx Bake (https://docs.docker.com/build/bake/).
#
#   bun run images:build                                   # all 5 platform images (default group)
#   bun run images:release                                 # push all 5 platform images
#   docker buildx bake -f docker-bake.hcl --print          # resolved config
#   docker buildx bake -f docker-bake.hcl idp-only --load  # Core + IDP + Web + Keycloak
#   docker buildx bake -f docker-bake.hcl fraud-only --load # Core + Fraud Shield + Web + Keycloak
#
# Every variable can be set from the environment of the same name:
#   REPODY_IMAGE_REGISTRY=ghcr.io/org REPODY_IMAGE_TAG=v2.0.0 \
#   REPODY_IMAGE_PLATFORMS=linux/amd64,linux/arm64 bun run images:release

variable "REPODY_IMAGE_REGISTRY" {
  default = ""
}

variable "REPODY_IMAGE_TAG" {
  default = "dev"
  validation {
    condition     = REPODY_IMAGE_TAG != "" && REPODY_IMAGE_TAG != "latest"
    error_message = "REPODY_IMAGE_TAG must be an immutable tag such as a semver or git SHA (not empty or \"latest\")."
  }
}

variable "REPODY_CORE_IMAGE_TAG" {
  default = REPODY_IMAGE_TAG
}

variable "REPODY_IDP_IMAGE_TAG" {
  default = REPODY_IMAGE_TAG
}

variable "REPODY_FRAUD_IMAGE_TAG" {
  default = REPODY_IMAGE_TAG
}

variable "REPODY_WEB_IMAGE_TAG" {
  default = REPODY_IMAGE_TAG
}

variable "REPODY_KEYCLOAK_IMAGE_TAG" {
  default = REPODY_IMAGE_TAG
}

# Comma-separated, e.g. linux/amd64,linux/arm64. Empty = builder's host platform.
variable "REPODY_IMAGE_PLATFORMS" {
  default = ""
}

variable "NEXT_PUBLIC_BUGSINK_DSN" {
  default = ""
}

function "image" {
  params = [name, tag]
  result = REPODY_IMAGE_REGISTRY != "" ? "${REPODY_IMAGE_REGISTRY}/${name}:${tag}" : "${name}:${tag}"
}

# Default group: the full Core-only platform (5 images).
group "default" {
  targets = ["core", "idp", "fraud", "web", "keycloak"]
}

# Explicit alias for the full platform.
group "platform" {
  targets = ["core", "idp", "fraud", "web", "keycloak"]
}

# IDP-only bundle (Core Spine + stateless IDP worker + Web + Keycloak).
group "idp-only" {
  targets = ["core", "idp", "web", "keycloak"]
}

# Fraud-only bundle (Core Spine + Fraud Shield worker + Web + Keycloak).
group "fraud-only" {
  targets = ["core", "fraud", "web", "keycloak"]
}

# Filled by docker/metadata-action in CI (OCI labels); empty locally.
target "docker-metadata-action" {}

target "_common" {
  inherits  = ["docker-metadata-action"]
  platforms = REPODY_IMAGE_PLATFORMS != "" ? split(",", REPODY_IMAGE_PLATFORMS) : []
}

# Core Spine (single HTTP API, Postgres owner, Hatchet durable orchestrator).
target "core" {
  inherits   = ["_common"]
  context    = "."
  dockerfile = "services/core/Dockerfile"
  target     = "core"
  tags       = [image("repody-core", REPODY_CORE_IMAGE_TAG)]
}

# Stateless IDP extraction worker (Hatchet worker, pool=idp, zero DB/HTTP API).
target "idp" {
  inherits   = ["_common"]
  context    = "."
  dockerfile = "services/idp/Dockerfile"
  target     = "idp"
  tags       = [image("repody-idp", REPODY_IDP_IMAGE_TAG)]
}

# Stateless Fraud Shield worker (Hatchet worker, pool=fraud, zero DB/HTTP API).
target "fraud" {
  inherits   = ["_common"]
  context    = "."
  dockerfile = "services/fraud/Dockerfile"
  target     = "fraud"
  tags       = [image("repody-fraud", REPODY_FRAUD_IMAGE_TAG)]
}

target "web" {
  inherits   = ["_common"]
  context    = "."
  dockerfile = "Dockerfile.web"
  args = {
    NEXT_PUBLIC_BUGSINK_DSN = NEXT_PUBLIC_BUGSINK_DSN
  }
  tags = [image("repody-web", REPODY_WEB_IMAGE_TAG)]
}

# Production Keycloak: optimized build with the realm baked in (deploy/keycloak/Dockerfile).
target "keycloak" {
  inherits = ["_common"]
  context  = "deploy/keycloak"
  tags     = [image("repody-keycloak", REPODY_KEYCLOAK_IMAGE_TAG)]
}
