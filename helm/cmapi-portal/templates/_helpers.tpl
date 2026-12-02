{{/* The labels Helm's best practices recommend on every object (helm.sh/docs, "Labels and Annotations"). Never in a selector:
the selectors are the plain manifests' own, so a Deployment the plain YAML made keeps its immutable selector under the chart. */}}
{{- define "cmapi.helmLabels" -}}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{/* The cmapi-portal image, by digest only: a deployment is by digest (deploy/render.sh), so a tag fails the render. */}}
{{- define "cmapi.portalImage" -}}
{{- $image := required "images.portal is required: ghcr.io/ephico2real2/cmapi-portal@sha256:<64 hex>" .Values.images.portal -}}
{{- if not (regexMatch "^[^@\\s]+@sha256:[0-9a-f]{64}$" $image) -}}
{{- fail (printf "images.portal %q is not <repository>@sha256:<64 hex>: a deployment is by digest only" $image) -}}
{{- end -}}
{{- $image -}}
{{- end }}
