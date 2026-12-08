# Read-only, non-root, zero-egress OCI container for DIMAGGI Coherent-Cluster Pilots.
# Contains zero outbound network clients; writes logs strictly to mounted /output volume.
FROM python:3.12-slim

LABEL org.opencontainers.image.title="dimaggi-coherent-cluster-kit" \
      org.opencontainers.image.version="1.1.0" \
      org.opencontainers.image.description="Read-only coherent-cluster fabric qualification validator & dry-run collector"

RUN useradd -m -u 10001 -s /usr/sbin/nologin dimaggi
WORKDIR /app

COPY --chown=dimaggi:dimaggi schema/ /app/schema/
COPY --chown=dimaggi:dimaggi fabric_validator.py /app/fabric_validator.py
COPY --chown=dimaggi:dimaggi collector.py /app/collector.py

USER 10001:10001
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

ENTRYPOINT ["python3", "/app/collector.py"]
CMD ["--dry-run", "--scenario", "coherent-ib-h100-pass", "--out-dir", "/output"]
