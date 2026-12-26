# opensme/web — storefront binary build metadata
#
# Build (on the remote build host, AGENTS.md):
#   rsync -a images/web/ <buildhost>:builds/opensme-web/src/
#   ssh <buildhost> 'cd builds/opensme-web/src \
#     && rustup target add x86_64-unknown-linux-musl \
#     && cargo build --release --target x86_64-unknown-linux-musl'
#
# Deploy (runtime host with docker):
#   scp <buildhost>:builds/opensme-web/src/target/x86_64-unknown-linux-musl/release/opensme-web .
#   docker build -t opensme/web:0.1.0 .
#
# Tests (build host): cargo test  (validate.rs unit tests, template
# compile is checked by the build itself — askama compiles templates
# at compile time)
#
# Config (env): REST_URL, CMS_LOGIN_EMAIL, CMS_LOGIN_PASSWORD,
# CACHE_TTL_SECS, WEB_COMPANY_NAME, BIND_ADDR
