# SPDX-License-Identifier: Apache-2.0
# loki — Nix build of the fleet log aggregator (nixpkgs grafana-loki).
#
# Why: the pinned grafana/loki:3.0.0 (mid-2024) carried AFFECTED/under-
# investigation Go-toolchain debt in sbom-triage.json (CVE-2024-24790,
# CVE-2025-68121, CVE-2026-33186). The nixpkgs 26.11 build (3.7.10) is
# compiled with a patched toolchain and current loki code.
#
# Runtime contract (fleet monitoring role — do not move):
#   command: -config.file=/etc/loki/config.yml (read-only bind)
#   data:    /tmp/loki (named volume loki_data over it, runs as root)
#   health:  wget -qO- http://localhost:3101/ready
{
  pkgs,
  lib,
}: let
  version = pkgs.grafana-loki.version;

  shkit = pkgs.runCommand "loki-shkit" {} ''
    mkdir -p $out/bin
    for app in sh env ls mkdir sleep cat echo grep; do
      ln -s ${pkgs.busybox}/bin/busybox $out/bin/$app
    done
    # fleet healthcheck: ["CMD","wget","-qO-","http://localhost:3101/ready"]
    ln -s ${pkgs.busybox}/bin/busybox $out/bin/wget
  '';

  etcFiles = pkgs.runCommand "loki-etc" {} ''
    mkdir -p $out/etc
    cat > $out/etc/passwd <<'EOF'
root:x:0:0:root:/root:/bin/false
loki:x:10001:10001:loki:/tmp/loki:/bin/false
nobody:x:65534:65534:nobody:/:/bin/false
EOF
    cat > $out/etc/group <<'EOF'
root:x:0:
loki:x:10001:
nobody:x:65534:
EOF
  '';
in
pkgs.dockerTools.streamLayeredImage {
  name = "loki";
  tag = "${version}-nix-flake";

  contents = [
    pkgs.grafana-loki
    shkit
    etcFiles
  ];

  config = {
    # The fleet template overrides with `user: root`; default stays
    # non-root for other consumers.
    User = "10001:10001";
    Entrypoint = ["/bin/loki"];
    Cmd = ["-config.file=/etc/loki/config.yml"];
    Env = [
      "PATH=/bin"
      "SSL_CERT_FILE=/etc/ssl/certs/ca-bundle.crt"
    ];
    ExposedPorts = {
      "3100/tcp" = {};
      "3101/tcp" = {};
    };
  };

  fakeRootCommands = ''
    mkdir -p tmp/loki etc/loki
    chmod 0777 tmp/loki
    cat etc/passwd > etc/passwd.tmp && rm -f etc/passwd \
      && mv etc/passwd.tmp etc/passwd && chmod 0444 etc/passwd
    cat etc/group > etc/group.tmp && rm -f etc/group \
      && mv etc/group.tmp etc/group && chmod 0444 etc/group
  '';
  enableFakechroot = true;

  maxLayers = 20;
}
