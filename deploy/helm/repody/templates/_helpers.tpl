{{- define "repody.fullname" -}}
{{- if .Values.fullnameOverride -}}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- $name := default .Chart.Name .Values.nameOverride -}}
{{- if contains $name .Release.Name -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}
{{- end }}

{{- define "repody.labels" -}}
helm.sh/chart: {{ .Chart.Name }}-{{ .Chart.Version }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/part-of: repody
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}

{{/* Selector labels for one component: (dict "root" $ "component" "api") */}}
{{- define "repody.selectorLabels" -}}
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/component: {{ .component }}
{{- end }}

{{/* Core Spine is active when explicitly enabled OR whenever Fraud Shield is enabled. */}}
{{- define "repody.coreEnabled" -}}
{{- if or .Values.modules.core.enabled .Values.modules.fraud.enabled -}}true{{- end -}}
{{- end }}

{{/* Comma-separated enabled product modules (idp, fraud, or idp,fraud). */}}
{{- define "repody.enabledModules" -}}
{{- $mods := list -}}
{{- if .Values.modules.idp.enabled -}}
{{- $mods = append $mods "idp" -}}
{{- end -}}
{{- if .Values.modules.fraud.enabled -}}
{{- $mods = append $mods "fraud" -}}
{{- end -}}
{{- join "," $mods -}}
{{- end }}

{{/* image reference: (dict "image" .Values.images.backend "root" $) — digest wins over tag */}}
{{- define "repody.image" -}}
{{- if .image.digest -}}
{{- printf "%s@%s" .image.repository .image.digest -}}
{{- else -}}
{{- printf "%s:%s" .image.repository (.image.tag | default .root.Chart.AppVersion | toString) -}}
{{- end -}}
{{- end }}

{{/* Pod spec fields shared by every workload (restricted PSA + OpenShift restricted-v2). */}}
{{- define "repody.podDefaults" -}}
automountServiceAccountToken: false
securityContext:
  runAsNonRoot: true
  seccompProfile:
    type: RuntimeDefault
{{- with .root.Values.imagePullSecrets }}
imagePullSecrets:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- with .root.Values.topologySpreadConstraints }}
topologySpreadConstraints:
  - maxSkew: {{ .maxSkew }}
    topologyKey: {{ .topologyKey }}
    whenUnsatisfiable: {{ .whenUnsatisfiable }}
    labelSelector:
      matchLabels:
        {{- include "repody.selectorLabels" $ | nindent 8 }}
{{- end }}
{{- end }}

{{/* Every container: no privileges, and a read-only root filesystem (writable paths are
emptyDir volumes: /tmp everywhere, the Next.js cache on the web pods). */}}
{{- define "repody.containerSecurityContext" -}}
allowPrivilegeEscalation: false
capabilities:
  drop: [ALL]
readOnlyRootFilesystem: true
runAsNonRoot: true
seccompProfile:
  type: RuntimeDefault
{{- end }}

{{/* Backend containers: settings from the ConfigMap. */}}
{{- define "repody.backendEnvFrom" -}}
envFrom:
  - configMapRef:
      name: {{ include "repody.fullname" . }}-config
{{- end }}

{{/* Resolve Secret name for a per-service override, falling back to top-level existingSecret. */}}
{{- define "repody.secretName" -}}
{{- $secret := default .root.Values.existingSecret .override -}}
{{- required "existingSecret is required" $secret -}}
{{- end }}

{{/* Only the Secret keys the IDP API and workers read (not the web's Better Auth secrets). */}}
{{- define "repody.backendSecretEnv" -}}
{{- $secret := required "existingSecret is required" .Values.existingSecret -}}
{{- $dbSecret := include "repody.secretName" (dict "root" . "override" .Values.database.existingSecret) -}}
{{- $dbKey := default "AUDIT_DATABASE_URL" .Values.database.secretKey -}}
- name: AUDIT_DATABASE_URL
  valueFrom:
    secretKeyRef: { name: {{ $dbSecret }}, key: {{ $dbKey }} }
{{- range $key := list "HATCHET_CLIENT_TOKEN" "AUDIT_S3_ACCESS_KEY" "AUDIT_S3_SECRET_KEY" }}
- name: {{ $key }}
  valueFrom:
    secretKeyRef: { name: {{ $secret }}, key: {{ $key }} }
{{- end }}
- name: AUDIT_INFERENCE_API_KEY
  valueFrom:
    secretKeyRef: { name: {{ $secret }}, key: AUDIT_INFERENCE_API_KEY, optional: true }
# The admin area's Keycloak service account (repody-admin): without it, Admin cannot manage users.
- name: AUDIT_KEYCLOAK_ADMIN_CLIENT_SECRET
  valueFrom:
    secretKeyRef: { name: {{ $secret }}, key: KEYCLOAK_ADMIN_CLIENT_SECRET, optional: true }
# Cloudflare Turnstile, for access requests (only when they are on).
- name: AUDIT_TURNSTILE_SECRET
  valueFrom:
    secretKeyRef: { name: {{ $secret }}, key: TURNSTILE_SECRET, optional: true }
# Errors go to Bugsink (or any Sentry-compatible server) through the Sentry SDK, tagged with the
# release that raised them.
- name: SENTRY_DSN
  valueFrom:
    secretKeyRef: { name: {{ $secret }}, key: BUGSINK_DSN, optional: true }
- name: SENTRY_RELEASE
  value: {{ .Values.images.backend.tag | default .Chart.AppVersion | quote }}
{{- end }}

{{/* Environment variables shared by repody-core API and Hatchet worker. */}}
{{- define "repody.coreEnv" -}}
{{- $secret := required "existingSecret is required" .Values.existingSecret -}}
{{- $dbSecret := include "repody.secretName" (dict "root" . "override" .Values.core.database.existingSecret) -}}
{{- $dbKey := default "REPODY_CORE_DATABASE_URL" .Values.core.database.secretKey -}}
{{- $licSecret := include "repody.secretName" (dict "root" . "override" .Values.license.existingSecret) -}}
{{- $licTokenKey := default "REPODY_LICENSE_TOKEN" .Values.license.tokenKey -}}
{{- $licPubKey := default "REPODY_LICENSE_PUBLIC_KEY" .Values.license.publicKeyKey -}}
- name: REPODY_CORE_DEPLOYMENT_ENVIRONMENT
  value: {{ index .Values.config "AUDIT_DEPLOYMENT_ENVIRONMENT" | default "production" | toString | quote }}
- name: REPODY_CORE_DATABASE_URL
  valueFrom:
    secretKeyRef: { name: {{ $dbSecret }}, key: {{ $dbKey }} }
- name: REPODY_CORE_DB_POOL_SIZE
  value: {{ .Values.core.database.poolSize | default 10 | toString | quote }}
- name: REPODY_CORE_OIDC_ENABLED
  value: {{ index .Values.config "AUDIT_OIDC_ENABLED" | default "true" | toString | quote }}
{{- with (index .Values.config "AUDIT_OIDC_ISSUER") }}
- name: REPODY_CORE_OIDC_ISSUER
  value: {{ . | toString | quote }}
{{- end }}
{{- $coreAudience := default (index .Values.config "AUDIT_OIDC_AUDIENCE") .Values.core.oidcAudience }}
{{- with $coreAudience }}
- name: REPODY_CORE_OIDC_AUDIENCE
  value: {{ . | toString | quote }}
{{- end }}
{{- with (index .Values.config "AUDIT_OIDC_JWKS_URL") }}
- name: REPODY_CORE_OIDC_JWKS_URL
  value: {{ . | toString | quote }}
{{- end }}
- name: REPODY_CORE_LICENSE_TOKEN
  valueFrom:
    secretKeyRef: { name: {{ $licSecret }}, key: {{ $licTokenKey }}, optional: true }
- name: REPODY_CORE_LICENSE_PUBLIC_KEY_PEM
  valueFrom:
    secretKeyRef: { name: {{ $licSecret }}, key: {{ $licPubKey }}, optional: true }
- name: REPODY_CORE_HATCHET_ENABLED
  value: {{ ternary "true" "false" .Values.core.worker.enabled | quote }}
- name: REPODY_CORE_APPROVAL_SLA_HOURS
  value: {{ .Values.core.approvalSlaHours | default 72 | toString | quote }}
- name: HATCHET_CLIENT_TOKEN
  valueFrom:
    secretKeyRef:
      name: {{ $secret }}
      key: HATCHET_CLIENT_TOKEN
      {{- if not .Values.core.worker.enabled }}
      optional: true
      {{- end }}
- name: SENTRY_DSN
  valueFrom:
    secretKeyRef: { name: {{ $secret }}, key: BUGSINK_DSN, optional: true }
- name: SENTRY_RELEASE
  value: {{ .Values.images.core.tag | default .Chart.AppVersion | quote }}
{{- end }}

{{/* Environment variables shared by repody-fraud API and CPU/GPU Hatchet workers. */}}
{{- define "repody.fraudEnv" -}}
{{- $secret := required "existingSecret is required" .Values.existingSecret -}}
{{- $dbSecret := include "repody.secretName" (dict "root" . "override" .Values.fraud.database.existingSecret) -}}
{{- $dbKey := default "FRAUD_DATABASE_URL" .Values.fraud.database.secretKey -}}
{{- $s3Secret := include "repody.secretName" (dict "root" . "override" .Values.fraud.s3.existingSecret) -}}
{{- $s3AccessKey := default "AUDIT_S3_ACCESS_KEY" .Values.fraud.s3.accessKeySecretKey -}}
{{- $s3SecretKey := default "AUDIT_S3_SECRET_KEY" .Values.fraud.s3.secretKeySecretKey -}}
{{- $s3Endpoint := default (index .Values.config "AUDIT_S3_ENDPOINT_URL") .Values.fraud.s3.endpointUrl -}}
- name: FRAUD_DEPLOYMENT_ENVIRONMENT
  value: {{ index .Values.config "AUDIT_DEPLOYMENT_ENVIRONMENT" | default "production" | toString | quote }}
- name: FRAUD_DATABASE_URL
  valueFrom:
    secretKeyRef: { name: {{ $dbSecret }}, key: {{ $dbKey }} }
- name: FRAUD_DB_POOL_SIZE
  value: {{ .Values.fraud.database.poolSize | default 10 | toString | quote }}
{{- with $s3Endpoint }}
- name: FRAUD_S3_ENDPOINT_URL
  value: {{ . | toString | quote }}
{{- end }}
- name: FRAUD_S3_REGION
  value: {{ .Values.fraud.s3.region | default "us-east-1" | quote }}
- name: FRAUD_S3_BUCKET
  value: {{ .Values.fraud.s3.bucket | default "fraud-artifacts" | quote }}
- name: FRAUD_S3_ACCESS_KEY
  valueFrom:
    secretKeyRef: { name: {{ $s3Secret }}, key: {{ $s3AccessKey }} }
- name: FRAUD_S3_SECRET_KEY
  valueFrom:
    secretKeyRef: { name: {{ $s3Secret }}, key: {{ $s3SecretKey }} }
- name: FRAUD_OIDC_ENABLED
  value: {{ index .Values.config "AUDIT_OIDC_ENABLED" | default "true" | toString | quote }}
{{- with (index .Values.config "AUDIT_OIDC_ISSUER") }}
- name: FRAUD_OIDC_ISSUER
  value: {{ . | toString | quote }}
{{- end }}
{{- $fraudAudience := default (index .Values.config "AUDIT_OIDC_AUDIENCE") .Values.fraud.oidcAudience }}
{{- with $fraudAudience }}
- name: FRAUD_OIDC_AUDIENCE
  value: {{ . | toString | quote }}
{{- end }}
{{- with (index .Values.config "AUDIT_OIDC_JWKS_URL") }}
- name: FRAUD_OIDC_JWKS_URL
  value: {{ . | toString | quote }}
{{- end }}
- name: FRAUD_HATCHET_ENABLED
  value: {{ ternary "true" "false" (or .Values.fraud.workers.enabled .Values.fraud.gpuWorkers.enabled) | quote }}
- name: HATCHET_CLIENT_TOKEN
  valueFrom:
    secretKeyRef:
      name: {{ $secret }}
      key: HATCHET_CLIENT_TOKEN
      {{- if not (or .Values.fraud.workers.enabled .Values.fraud.gpuWorkers.enabled) }}
      optional: true
      {{- end }}
{{- with .Values.fraud.explainer.baseUrl }}
- name: FRAUD_EXPLAINER_BASE_URL
  value: {{ . | quote }}
- name: FRAUD_EXPLAINER_MODEL
  value: {{ $.Values.fraud.explainer.model | default "Qwen/Qwen3-VL-8B-Instruct" | quote }}
- name: FRAUD_EXPLAINER_API_KEY
  valueFrom:
    secretKeyRef:
      name: {{ $secret }}
      key: {{ $.Values.fraud.explainer.apiKeySecretKey | default "FRAUD_EXPLAINER_API_KEY" }}
      optional: true
{{- end }}
{{- range $k, $v := .Values.fraud.config }}
- name: {{ $k }}
  value: {{ $v | toString | quote }}
{{- end }}
- name: SENTRY_DSN
  valueFrom:
    secretKeyRef: { name: {{ $secret }}, key: BUGSINK_DSN, optional: true }
- name: SENTRY_RELEASE
  value: {{ .Values.images.fraud.tag | default .Chart.AppVersion | quote }}
{{- end }}
