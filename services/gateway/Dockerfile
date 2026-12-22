FROM nginx:1.27-alpine

LABEL org.opencontainers.image.title="obshub-gateway" \
      org.opencontainers.image.description="ObsHub Unified Nginx Gateway & Nightingale Menu Extension"

ENV NGINX_ENVSUBST_FILTER="OBSHUB_" \
    OBSHUB_DNS_RESOLVER="127.0.0.11" \
    OBSHUB_N9E_UPSTREAM="obshub-n9e:17000" \
    OBSHUB_LOG_ENGINE_UPSTREAM="obshub-log-engine:19680" \
    OBSHUB_SSL_UPSTREAM="obshub-ssl-monitor:19690" \
    OBSHUB_JAEGER_UPSTREAM="obshub-jaeger:16686" \
    OBSHUB_OTEL_HTTP_UPSTREAM="obshub-otel-collector:4318"

COPY services/gateway/nginx.conf.template /etc/nginx/templates/default.conf.template
COPY services/n9e-extension/ /etc/nginx/obshub/

EXPOSE 80

HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=3 \
    CMD wget -q -O /dev/null http://127.0.0.1/obshub-menu.js || exit 1
