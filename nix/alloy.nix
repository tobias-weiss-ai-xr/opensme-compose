# SPDX-License-Identifier: Apache-2.0
# alloy - Nix build of the fleet log collector (nixpkgs grafana-alloy).
#
# Why: grafana/promtail reached upstream EOL 2026-03-02 (3.6.11 is the
# final release; no rebased image will ever exist). The nixpkgs 26.11
# grafana-alloy (1.22.0) is the Grafana-recommended successor: it ingests
# the SAME promtail pipeline config via --config.format=promtail and is a
# Go 1.27 module build on a patched toolchain, so the Go-toolchain debt
# class that retired grafana/loki:3.0.0 and grafana/grafana:11.6.0 cannot
# reappear here.
#
# Runtime contract (fleet monitoring role - do not move):
#   command: --config.format=promtail --config.file=/etc/promtail/config.yml
#            --server.http.listen-addr=:9080 --storage.path=/tmp/alloy
#            (passed by the fleet role; the image ships Entrypoint only)
#   data:    /tmp/alloy (positions + storage, runs as root)
#   metrics: scraped by prometheus at :9080/metrics (converted promtail
#            pipelines expose loki_write_dropped_entries_total, not
#            promtail_dropped_entries_total); no healthcheck, so no
#            shkit/wget in the image.
{
  pkgs,
  lib,
}: let
  version = pkgs.grafana-alloy.version;

  etcFiles = pkgs.runCommand "alloy-etc" {} ''
    mkdir -p $out/etc
    cat > $out/etc/passwd <<'EOF'
root:x:0:0:root:/root:/bin/false
nobody:x:65534:65534:nobody:/:/bin/false
EOF
    cat > $out/etc/group <<'EOF'
root:x:0:
nobody:x:65534:
EOF
  '';
in
pkgs.dockerTools.streamLayeredImage {
  name = "alloy";
  tag = "${version}-nix-flake";

  contents = [
    pkgs.grafana-alloy
    pkgs.cacert
    etcFiles
  ];

  config = {
    # The fleet template overrides with `user: root`; 0:0 is the default
    # here (positions/storage under /tmp stay writable).
    User = "0:0";
    Entrypoint = ["/bin/alloy"];
    Env = [
      "PATH=/bin"
      "SSL_CERT_FILE=/etc/ssl/certs/ca-bundle.crt"
    ];
    ExposedPorts = {
      "9080/tcp" = {};
    };
  };

  fakeRootCommands = ''
    # Alloy writes positions + storage under /tmp/alloy (the fleet
    # command passes --storage.path=/tmp/alloy); pre-create the tree so a
    # read-only root never blocks startup.
    mkdir -p tmp/alloy
    chmod 1777 tmp
    chmod 0777 tmp/alloy
    cat etc/passwd > etc/passwd.tmp && rm -f etc/passwd \
      && mv etc/passwd.tmp etc/passwd && chmod 0444 etc/passwd
    cat etc/group > etc/group.tmp && rm -f etc/group \
      && mv etc/group.tmp etc/group && chmod 0444 etc/group
  '';
  enableFakechroot = true;

  maxLayers = 20;
}
