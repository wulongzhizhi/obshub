FROM nginx:1.27-alpine

LABEL org.opencontainers.image.title="obshub-gateway" \
      org.opencontainers.image.description="ObsHub Unified Nginx Gateway & Nightingale Menu Extension"

COPY services/gateway/nginx.conf /etc/nginx/conf.d/default.conf
COPY services/n9e-extension/ /etc/nginx/obshub/

EXPOSE 80

HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=3 \
    CMD wget -q -O /dev/null http://127.0.0.1/obshub-menu.js || exit 1
