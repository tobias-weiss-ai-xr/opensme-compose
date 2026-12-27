# opensme/web — storefront binary build metadata

Two build paths produce the same `opensme/web:<version>` tag.

## A) In-repo docker build (default — demo.sh / demo-live.sh / bootstrap.sh / CI)

```bash
docker build -t opensme/web:0.1.0 images/web
```

The Dockerfile's first stage compiles the static musl binary inside
docker (pure-Rust deps: reqwest without a TLS stack, askama compiles
templates at build time — only musl-dev needed). `services/web.yml`
carries the matching `build:` section, so compose auto-builds the image
on `up -d` whenever it is missing — demo and CI hosts need no manual
step. Fleet/tenant hosts import the image first (path B), so the build
stage is skipped there.

Local iteration: `make build-web` (forced rebuild) — the workstation
policy (AGENTS.md) bans LOCAL cargo builds; the compile runs inside
docker, never in a host toolchain.

## B) Remote-binary flow (VPS hosts without docker build capacity)

For hosts where `docker build` is unusable (e.g. the OpenVZ live host:
no container egress, poisoned `docker load`), build on the remote build
host and import:

```bash
# build host:
rsync -a images/web/ <buildhost>:builds/opensme-web/src/
ssh <buildhost> 'cd builds/opensme-web/src \
  && rustup target add x86_64-unknown-linux-musl \
  && cargo build --release --target x86_64-unknown-linux-musl'
scp <buildhost>:builds/opensme-web/src/target/x86_64-unknown-linux-musl/release/opensme-web .

# runtime host (binary next to you):
tar -C . -cf /tmp/web.tar opensme-web
docker import \
  --change 'ENTRYPOINT ["/usr/local/bin/opensme-web"]' \
  --change 'ENV BIND_ADDR=0.0.0.0:8080' \
  --change 'USER 65534:65534' \
  --change 'EXPOSE 8080' \
  /tmp/web.tar opensme/web:0.1.0
```

The imported image satisfies compose's only-if-absent build, so the
fleet flow never compiles anything.

## Tests (build host or any machine with cargo)

```bash
cargo test   # validate.rs unit tests; askama compiles templates at build time
```

## Config (env)

`REST_URL`, `CMS_LOGIN_EMAIL`, `CMS_LOGIN_PASSWORD`, `CACHE_TTL_SECS`,
`WEB_COMPANY_NAME`, `BIND_ADDR`
