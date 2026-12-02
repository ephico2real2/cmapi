{{/* The labels Helm's best practices recommend on every object (helm.sh/docs, "Labels and Annotations"). Never in a selector:
the selectors are the plain manifests' own, so a Deployment the plain YAML made keeps its immutable selector under the chart. */}}
{{- define "cmapi.helmLabels" -}}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{/* The cmapi image, by the rule of deploy/render.sh (check_image): by digest only, from its GHCR repository or CRC's internal
registry. A tag, or a digest of any other repository, fails the render. */}}
{{- define "cmapi.image" -}}
{{- $image := required "images.cmapi is required: ghcr.io/ephico2real2/cmapi@sha256:<64 hex>" .Values.images.cmapi -}}
{{- if not (regexMatch "^(ghcr\\.io/ephico2real2|image-registry\\.openshift-image-registry\\.svc:5000/cmapi)/cmapi@sha256:[0-9a-f]{64}$" $image) -}}
{{- fail (printf "images.cmapi %q is not ghcr.io/ephico2real2/cmapi@sha256:<64 hex> or the internal registry's: a deployment is by digest only" $image) -}}
{{- end -}}
{{- $image -}}
{{- end }}

{{/* checksum/config: the worker reads cmapi-env, cmapi-config and cmapi-trust once, at start, so a change to any of them must change
the pod template (Helm's "Automatically Roll Deployments"). They are cmapi-instance's, rendered from the same `config` values,
so the hash is over those values. Without them there is no restart on a change, so the render stops. */}}
{{- define "cmapi.configChecksum" -}}
{{- $c := required "config is required: give cmapi-worker the values file of cmapi-instance (helm/README.md)" .Values.config -}}
{{- $_ := required "config.files.instance.yaml is required: give cmapi-worker the values file of cmapi-instance" (index (default dict $c.files) "instance.yaml") -}}
{{- $c | toJson | sha256sum -}}
{{- end }}
