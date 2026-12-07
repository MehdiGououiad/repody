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

{{/* Selector labels for one component: (dict "root" $ "component" "core") */}}
{{- define "repody.selectorLabels" -}}
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/component: {{ .component }}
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

{{/* image reference: (dict "image" .Values.images.core "root" $) — digest wins over tag */}}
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

{{/* Every container: no privileges, and a read-only root filesystem. */}}
{{- define "repody.containerSecurityContext" -}}
allowPrivilegeEscalation: false
capabilities:
  drop: [ALL]
readOnlyRootFilesystem: true
runAsNonRoot: true
seccompProfile:
  type: RuntimeDefault
{{- end }}

{{/* Shared non-secret settings from the ConfigMap. */}}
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

{{/* Environment variables shared by repody-core API and Hatchet worker. */}}
{{- define "repody.coreEnv" -}}
{{- $secret := required "existingSecret is required" .Values.existingSecret -}}
{{- $dbSecret := include "repody.secretName" (dict "root" . "override" .Values.core.database.existingSecret) -}}
{{- $dbKey := default "REPODY_CORE_DATABASE_URL" .Values.core.database.secretKey -}}
{{- $licSecret := include "repody.secretName" (dict "root" . "override" .Values.license.existingSecret) -}}
{{- $licTokenKey := default "REPODY_LICENSE_TOKEN" .Values.license.tokenKey -}}
{{- $licPubKey := default "REPODY_LICENSE_PUBLIC_KEY" .Values.license.publicKeyKey -}}
{{- $coreS3 := .Values.core.s3 | default dict -}}
{{- $s3Secret := include "repody.secretName" (dict "root" . "override" $coreS3.existingSecret) -}}
{{- $s3AccessKey := default "AUDIT_S3_ACCESS_KEY" $coreS3.accessKeySecretKey -}}
{{- $s3SecretKey := default "AUDIT_S3_SECRET_KEY" $coreS3.secretKeySecretKey -}}
{{- $s3Endpoint := default (index .Values.config "AUDIT_S3_ENDPOINT_URL") $coreS3.endpointUrl -}}
- name: REPODY_CORE_DEPLOYMENT_ENVIRONMENT
  value: {{ index .Values.config "AUDIT_DEPLOYMENT_ENVIRONMENT" | default "production" | toString | quote }}
- name: REPODY_CORE_LOG_JSON
  value: {{ index .Values.config "AUDIT_LOG_JSON" | default "true" | toString | quote }}
- name: REPODY_CORE_DATABASE_URL
  valueFrom:
    secretKeyRef: { name: {{ $dbSecret }}, key: {{ $dbKey }} }
- name: REPODY_CORE_DB_POOL_SIZE
  value: {{ .Values.core.database.poolSize | default 10 | toString | quote }}
{{- with $s3Endpoint }}
- name: REPODY_CORE_S3_ENDPOINT_URL
  value: {{ . | toString | quote }}
{{- end }}
- name: REPODY_CORE_S3_REGION
  value: {{ $coreS3.region | default "us-east-1" | quote }}
- name: REPODY_CORE_S3_BUCKET
  value: {{ index .Values.config "AUDIT_S3_BUCKET" | default "audit-documents" | toString | quote }}
{{- if .Values.modules.fraud.enabled }}
- name: REPODY_CORE_S3_SOURCE_BUCKETS
  value: {{ .Values.fraud.s3.bucket | default "fraud-artifacts" | quote }}
{{- end }}
- name: REPODY_CORE_S3_ACCESS_KEY
  valueFrom:
    secretKeyRef: { name: {{ $s3Secret }}, key: {{ $s3AccessKey }} }
- name: REPODY_CORE_S3_SECRET_KEY
  valueFrom:
    secretKeyRef: { name: {{ $s3Secret }}, key: {{ $s3SecretKey }} }
- name: REPODY_CORE_ENABLED_MODULES
  value: {{ include "repody.enabledModules" . | quote }}
- name: REPODY_CORE_OIDC_ENABLED
  value: {{ index .Values.config "AUDIT_OIDC_ENABLED" | default "true" | toString | quote }}
- name: REPODY_CORE_TENANCY
  value: {{ index .Values.config "AUDIT_TENANCY" | default "shared" | toString | quote }}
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
{{- with (index .Values.config "AUDIT_KEYCLOAK_INTERNAL_ISSUER") }}
- name: REPODY_CORE_KEYCLOAK_INTERNAL_ISSUER
  value: {{ . | toString | quote }}
{{- end }}
- name: REPODY_CORE_KEYCLOAK_ADMIN_CLIENT_SECRET
  valueFrom:
    secretKeyRef: { name: {{ $secret }}, key: KEYCLOAK_ADMIN_CLIENT_SECRET, optional: true }
{{- with (index .Values.config "AUDIT_CREDITS_ENFORCED") }}
- name: REPODY_CORE_CREDITS_ENFORCED
  value: {{ . | toString | quote }}
{{- end }}
{{- with (index .Values.config "AUDIT_ACCESS_REQUESTS_ENABLED") }}
- name: REPODY_CORE_ACCESS_REQUESTS_ENABLED
  value: {{ . | toString | quote }}
{{- end }}
{{- with (index .Values.config "AUDIT_ACCESS_REQUEST_ORIGIN") }}
- name: REPODY_CORE_ACCESS_REQUEST_ORIGIN
  value: {{ . | toString | quote }}
{{- end }}
- name: REPODY_CORE_ACCESS_REQUEST_TURNSTILE_SECRET
  valueFrom:
    secretKeyRef: { name: {{ $secret }}, key: TURNSTILE_SECRET, optional: true }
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

{{/* Environment variables for stateless repody-idp Hatchet workers (zero DB or Keycloak secrets). */}}
{{- define "repody.idpWorkerEnv" -}}
{{- $secret := required "existingSecret is required" .Values.existingSecret -}}
{{- range $key := list "HATCHET_CLIENT_TOKEN" "AUDIT_S3_ACCESS_KEY" "AUDIT_S3_SECRET_KEY" }}
- name: {{ $key }}
  valueFrom:
    secretKeyRef: { name: {{ $secret }}, key: {{ $key }} }
{{- end }}
- name: AUDIT_INFERENCE_API_KEY
  valueFrom:
    secretKeyRef: { name: {{ $secret }}, key: AUDIT_INFERENCE_API_KEY, optional: true }
{{- if .Values.modules.fraud.enabled }}
- name: AUDIT_S3_SOURCE_BUCKETS
  value: {{ .Values.fraud.s3.bucket | default "fraud-artifacts" | quote }}
{{- end }}
- name: SENTRY_DSN
  valueFrom:
    secretKeyRef: { name: {{ $secret }}, key: BUGSINK_DSN, optional: true }
- name: SENTRY_RELEASE
  value: {{ .Values.images.idp.tag | default .Chart.AppVersion | quote }}
{{- end }}

{{/* Environment variables for stateless repody-fraud Hatchet workers (zero DB or Keycloak secrets). */}}
{{- define "repody.fraudEnv" -}}
{{- $secret := required "existingSecret is required" .Values.existingSecret -}}
{{- $s3Secret := include "repody.secretName" (dict "root" . "override" .Values.fraud.s3.existingSecret) -}}
{{- $s3AccessKey := default "AUDIT_S3_ACCESS_KEY" .Values.fraud.s3.accessKeySecretKey -}}
{{- $s3SecretKey := default "AUDIT_S3_SECRET_KEY" .Values.fraud.s3.secretKeySecretKey -}}
{{- $s3Endpoint := default (index .Values.config "AUDIT_S3_ENDPOINT_URL") .Values.fraud.s3.endpointUrl -}}
- name: FRAUD_DEPLOYMENT_ENVIRONMENT
  value: {{ index .Values.config "AUDIT_DEPLOYMENT_ENVIRONMENT" | default "production" | toString | quote }}
- name: FRAUD_LOG_JSON
  value: {{ index .Values.config "AUDIT_LOG_JSON" | default "true" | toString | quote }}
{{- with $s3Endpoint }}
- name: FRAUD_S3_ENDPOINT_URL
  value: {{ . | toString | quote }}
{{- end }}
- name: FRAUD_S3_REGION
  value: {{ .Values.fraud.s3.region | default "us-east-1" | quote }}
- name: FRAUD_S3_BUCKET
  value: {{ .Values.fraud.s3.bucket | default "fraud-artifacts" | quote }}
- name: FRAUD_S3_SOURCE_BUCKETS
  value: {{ index .Values.config "AUDIT_S3_BUCKET" | default "audit-documents" | toString | quote }}
- name: FRAUD_S3_ACCESS_KEY
  valueFrom:
    secretKeyRef: { name: {{ $s3Secret }}, key: {{ $s3AccessKey }} }
- name: FRAUD_S3_SECRET_KEY
  valueFrom:
    secretKeyRef: { name: {{ $s3Secret }}, key: {{ $s3SecretKey }} }
- name: FRAUD_SANDBOX_RSS_MB
  value: {{ .Values.fraud.workers.sandboxRssMb | default 640 | toString | quote }}
- name: HATCHET_CLIENT_TOKEN
  valueFrom:
    secretKeyRef:
      name: {{ $secret }}
      key: HATCHET_CLIENT_TOKEN
- name: SENTRY_DSN
  valueFrom:
    secretKeyRef: { name: {{ $secret }}, key: BUGSINK_DSN, optional: true }
- name: SENTRY_RELEASE
  value: {{ .Values.images.fraud.tag | default .Chart.AppVersion | quote }}
{{- range $k, $v := .Values.fraud.config }}
- name: {{ $k }}
  value: {{ $v | toString | quote }}
{{- end }}
{{- end }}
