FROM flashcatcloud/categraf:latest AS src

FROM alpine:3.20

LABEL org.opencontainers.image.title="obshub-categraf" \
      org.opencontainers.image.description="ObsHub Slim Categraf Agent (Static Binary on Alpine)" \
      org.opencontainers.image.vendor="ObsHub"

RUN apk add --no-cache ca-certificates tzdata \
    && mkdir -p /etc/categraf/conf

COPY --from=src /usr/bin/categraf /usr/bin/categraf

ENTRYPOINT ["/usr/bin/categraf"]
CMD ["-configs", "/etc/categraf/conf"]
