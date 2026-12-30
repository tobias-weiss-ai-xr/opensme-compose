# opensme/web — openSME basic storefront runtime image.
#
# TWO build paths, same tag (opensme/web:<version>):
#
# A) IN-REPO (default; used by demo.sh / demo-live.sh / bootstrap.sh / CI):
#    plain `docker build images/web` — the first stage compiles the static
#    musl binary inside docker (pure-Rust deps: reqwest without a TLS
#    stack, askama compiles templates at build time; no C toolchain beyond
#    musl-dev). Compose auto-builds it on `up -d` whenever the image is
#    missing (services/web.yml carries the build: section).
#
# B) FLEET/REMOTE-BINARY (VPS hosts without docker build capacity, e.g.
#    the OpenVZ live host — see AGENTS.md): build on the remote build
#    host, ship the BINARY, import the image:
#      1. rsync images/web/ → build host, cargo build --release
#         --target x86_64-unknown-linux-musl
#      2. scp target/x86_64-unknown-linux-musl/release/opensme-web <host>:/tmp/
#      3. on <host>:
#         tar -C /tmp -cf /tmp/web.tar opensme-web
#         docker import --change 'ENTRYPOINT ["/usr/local/bin/opensme-web"]' \
#                       --change 'ENV BIND_ADDR=0.0.0.0:8080' \
#                       --change 'USER 65534:65534' \
#                       --change 'EXPOSE 8080' \
#                       --change 'RUN apk add --no-cache wget || true' \
#                       /tmp/web.tar opensme/web:<version>
#         (the live host flow keeps its docker import recipe; the image
#         then exists, so compose skips the build stage entirely)
#
# Either way the runtime stage below is the SAME minimal alpine.

# ── build stage: static musl binary ──────────────────────────
FROM rust:1.100-alpine AS build
RUN apk add --no-cache musl-dev
WORKDIR /build
COPY Cargo.toml ./
# Cargo.lock is generated on first build (committed lockfile TBD)
COPY src/ src/
COPY templates/ templates/
COPY static/ static/
RUN cargo build --release --target x86_64-unknown-linux-musl

# ── runtime stage: minimal alpine, non-root ──────────────────
FROM alpine:3.20
RUN apk add --no-cache wget
COPY --from=build /build/target/x86_64-unknown-linux-musl/release/opensme-web /usr/local/bin/opensme-web
ENV BIND_ADDR=0.0.0.0:8080
USER 65534:65534
EXPOSE 8080
ENTRYPOINT ["/usr/local/bin/opensme-web"]
