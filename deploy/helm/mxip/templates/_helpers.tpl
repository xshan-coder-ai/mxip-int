{{- define "mxip.image" -}}
{{- $r := .root.Values.global.imageRegistry -}}
{{- if .img.digest -}}{{ $r }}/{{ .img.repository }}@{{ .img.digest }}{{- else -}}{{ $r }}/{{ .img.repository }}:{{ .img.tag }}{{- end -}}
{{- end -}}

{{- define "mxip.podSecurity" -}}
securityContext:
  runAsNonRoot: true
  seccompProfile: { type: RuntimeDefault }
{{- end -}}

{{- define "mxip.containerSecurity" -}}
securityContext:
  allowPrivilegeEscalation: false
  readOnlyRootFilesystem: {{ .readOnly | default true }}
  capabilities: { drop: [ALL] }
{{- end -}}
