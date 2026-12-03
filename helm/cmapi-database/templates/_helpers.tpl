{{/* The labels Helm's best practices recommend on every object (helm.sh/docs, "Labels and Annotations"). */}}
{{- define "cmapi.helmLabels" -}}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{/* The Barman Cloud Plugin, by the name CloudNativePG calls it (plugin-barman-cloud v0.16.0, docs/usage.md). */}}
{{- define "cmapi.barmanPlugin" -}}barman-cloud.cloudnative-pg.io{{- end }}

{{/* The server name this Cluster archives under: its own name unless backup.serverName says otherwise. A restored Cluster must
archive under a new one, because CloudNativePG refuses to archive into a server's archive that is not empty ("Expected empty
archive", recovery.md, v1.30.1). */}}
{{- define "cmapi.archiveServerName" -}}
{{- default .Values.database.name .Values.database.backup.serverName -}}
{{- end }}
