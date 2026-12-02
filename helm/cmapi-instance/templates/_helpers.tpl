{{/* The labels Helm's best practices recommend on every object (helm.sh/docs, "Labels and Annotations"). Never in a selector:
the selectors are the plain manifests' own, so a Deployment the plain YAML made keeps its immutable selector under the chart. */}}
{{- define "cmapi.helmLabels" -}}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{/* The configuration that the api and the worker read once, at start. Each of the three charts is given the same values
file; this one writes the ConfigMaps, and cmapi-api and cmapi-worker hash the same values into checksum/config. */}}
{{- define "cmapi.config" -}}
{{- $c := required "config is required: the env, files and trustBundle of the instance (helm/README.md)" .Values.config -}}
{{- $_ := required "config.files is required: the instance's configuration files (instance.yaml and the others)" $c.files -}}
{{- $_ := required "config.files.instance.yaml is required" (index $c.files "instance.yaml") -}}
{{- $_ := required "config.trustBundle is required: the PEM bundle the pods trust (Keycloak's CA)" $c.trustBundle -}}
{{- $c | toJson -}}
{{- end }}
