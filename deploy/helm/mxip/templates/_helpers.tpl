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

{{/* mx-ops pod spec (P-015, M26): .root, .args */}}
{{- define "mxip.opsPod" -}}
{{- $v := .root.Values.opsTools }}
restartPolicy: Never
automountServiceAccountToken: false
{{- include "mxip.podSecurity" (dict "runAsUser" 10001) | nindent 0 }}
{{- include "mxip.pullSecrets" .root | nindent 0 }}
containers:
  - name: mxops
    image: {{ include "mxip.image" (dict "root" .root "img" $v.image) }}
    # commands and paths only: mxops refuses any token-like argument; tokens come from the Secret files below
    args: {{ toJson .args }}
    env:
      - { name: MXOPS_URL, value: {{ $v.url | quote }} }
      - { name: MXOPS_READ_TOKEN_FILE, value: /run/mx-ops/read }
      - { name: MXOPS_OPERATOR_TOKEN_FILE, value: /run/mx-ops/operator }
      - { name: MXOPS_APPROVER_TOKEN_FILE, value: /run/mx-ops/approver }
      - { name: MXOPS_APPROVER2_TOKEN_FILE, value: /run/mx-ops/approver2 }
    volumeMounts: [ { name: tokens, mountPath: /run/mx-ops, readOnly: true } ]
    resources: { requests: { cpu: 20m, memory: 32Mi }, limits: { memory: 64Mi } }
    {{- include "mxip.containerSecurity" (dict) | nindent 4 }}
volumes:
  # keys read, operator, approver, approver2 (each optional); tokens live at most 15 min, so the operations IdP (or
  # ESO from it) refreshes this Secret; never put tokens in values or args
  - name: tokens
    secret: { secretName: {{ $v.tokensSecret | quote }}, optional: true, defaultMode: 0440 }
{{- end -}}
