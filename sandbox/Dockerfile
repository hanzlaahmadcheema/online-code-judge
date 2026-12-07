FROM alpine:3.20

RUN apk add --no-cache \
    python3 \
    gcc \
    g++ \
    musl-dev \
    openjdk21-jdk

# Ensure non-root user (nobody: 65534) has a clean working directory
RUN mkdir -p /sandbox && chown 65534:65534 /sandbox
WORKDIR /sandbox
USER 65534:65534
