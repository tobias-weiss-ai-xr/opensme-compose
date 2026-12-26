# opensme/web — openSME basic storefront runtime image.
#
# The Rust binary is built on the remote build host (see AGENTS.md:
# Rust builds never run on the workstation). Flow:
#   1. rsync images/web/ → build host, cargo build --release
#      --target x86_64-unknown-linux-musl (pure-Rust deps: rustls,
#      no C — a static musl binary comes out)
#   2. ship target/x86_64-unknown-linux-musl/release/opensme-web
#      next to this Dockerfile on the runtime host
#   3. docker build -t opensme/web:<version> .
FROM alpine:3.20
RUN apk add --no-cache wget
COPY opensme-web /usr/local/bin/opensme-web
ENV BIND_ADDR=0.0.0.0:8080
USER 65534:65534
EXPOSE 8080
ENTRYPOINT ["/usr/local/bin/opensme-web"]
