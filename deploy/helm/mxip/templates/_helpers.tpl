{{- define "mxip.image" -}}
{{- $r := .root.Values.global.imageRegistry -}}
{{- $repo := ternary .img.repository (printf "%s/%s" $r .img.repository) (empty $r) -}}
{{- if .img.digest -}}{{ $repo }}@{{ .img.digest }}{{- else -}}{{ $repo }}:{{ .img.tag }}{{- end -}}
{{- end -}}

{{- define "mxip.pullSecrets" -}}
{{- with .Values.global.imagePullSecrets }}
imagePullSecrets: {{ toYaml . | nindent 2 }}
{{- end }}
{{- end -}}

{{- define "mxip.podSecurity" -}}
securityContext:
  runAsNonRoot: true
  {{- with .runAsUser }}
  runAsUser: {{ . }}
  {{- end }}
  {{- $g := hasKey . "runAsGroup" | ternary .runAsGroup .runAsUser }}
  {{- if not (kindIs "invalid" $g) }}{{- if ne (toString $g) "" }}
  runAsGroup: {{ $g }}
  fsGroup: {{ $g }}
  {{- end }}{{- end }}
  seccompProfile: { type: RuntimeDefault }
{{- end -}}

{{- define "mxip.containerSecurity" -}}
securityContext:
  allowPrivilegeEscalation: false
  {{- /* not `default true`: Helm's default treats an explicit false as empty */}}
  readOnlyRootFilesystem: {{ hasKey . "readOnly" | ternary .readOnly true }}
  capabilities: { drop: [ALL] }
{{- end -}}
