{{- /* The domain the chat lives under: ai.homelab.home -> homelab.home. */}}
{{- define "librechat.domain" -}}
{{- regexReplaceAll "^[^.]+\\." .Values.librechat.hostname "" -}}
{{- end }}
