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

# v0.3.18-opt: Inject root VERSION into nginx template & obshub-menu.js at build time
# so browser static-asset cache busting (?v=<VERSION>) stays automatically in sync on every release.
COPY VERSION /etc/nginx/obshub/VERSION
COPY services/gateway/nginx.conf.template /etc/nginx/templates/default.conf.template
COPY services/n9e-extension/ /etc/nginx/obshub/
RUN OBSHUB_VER="$(tr -d '[:space:]' < /etc/nginx/obshub/VERSION)" \
    && sed -i "s/__OBSHUB_VER__/${OBSHUB_VER}/g" /etc/nginx/templates/default.conf.template /etc/nginx/obshub/obshub-menu.js

EXPOSE 80

HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=3 \
    CMD wget -q -O /dev/null http://127.0.0.1/obshub-menu.js || exit 1
