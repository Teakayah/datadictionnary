{{/*
Thin helper macros for Data Dictionary's platform-app wrapper chart.
*/}}
{{- define "data-dictionary.redisFullname" -}}
{{- printf "%s-redis" (include "platform-app.fullname" .) -}}
{{- end -}}

{{- define "data-dictionary.redisUrl" -}}
{{- if .Values.redis.externalUrl -}}
{{- .Values.redis.externalUrl -}}
{{- else if .Values.redis.enabled -}}
{{- $scheme := ternary "rediss" "redis" (and .Values.redis.tls .Values.redis.tls.enabled) -}}
{{- printf "%s://%s:%d" $scheme (include "data-dictionary.redisFullname" .) (int (default 6379 .Values.redis.port)) -}}
{{- end -}}
{{- end -}}
