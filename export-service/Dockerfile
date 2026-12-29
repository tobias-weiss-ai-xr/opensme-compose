# Self-service personal data export (GDPR Art. 15 / Art. 20) - openSME.
#
# Internal-only by design (services/export-service.yml has no Traefik
# router): the public edge overlay lands with the OIDC login wiring, the
# same posture as services/intercom-broker.yml. The image is deliberately
# dependency-free: app.py is pure stdlib, so there is no requirement file,
# no build step and nothing to pin beyond the python base image.
FROM python:3.15-alpine

WORKDIR /app

# Read-only root filesystem in compose: never write bytecode next to the source.
ENV PYTHONDONTWRITEBYTECODE=1

# Non-root, no shell tooling: the process is a stdlib HTTP server that
# reads its config from the environment at START (never at import) and
# writes only under EXPORT_ARCHIVE_DIR.
COPY app.py ./

RUN mkdir -p /var/lib/opensme/export && chown -R 1000:1000 /var/lib/opensme \
    && cd /app && python -c "import ast,sys; ast.parse(open('app.py').read())"

USER 1000:1000
EXPOSE 8080
VOLUME ["/var/lib/opensme/export"]

# Liveness only: /healthz reports liveness plus the activation state, never
# a configuration value (see tests/00-static/check_export_service.py).
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=3).status == 200 else 1)"]

CMD ["python", "app.py", "--serve"]
