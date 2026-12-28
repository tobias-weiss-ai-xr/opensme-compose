# SPDX-License-Identifier: Apache-2.0
# grafana — Nix build of the fleet monitoring dashboard (nixpkgs grafana).
#
# Why: the upstream grafana/grafana image carried CVE-2025-68121 (Go
# crypto/tls verification bypass, fixed in go >= 1.24.13) as an AFFECTED
# entry in sbom-triage.json. The 11.6.0 upstream tag was built with a
# vulnerable toolchain; the nixpkgs 26.11 grafana (13.3.1) is built with a
# patched one — the debt clears with the build, not with a triage note.
#
# Runtime layout mirrors the upstream grafana/grafana image EXACTLY (the
# fleet role mounts provisioning + data at these paths — do not move):
#   - binary   /usr/share/grafana/bin/grafana (+ grafana-cli)
#   - assets   /usr/share/grafana/public, plugins bundled
#   - data     /var/lib/grafana   (fleet volume grafana_data, uid 472)
#   - config   /etc/grafana/grafana.ini (minimal stub; env carries paths)
#   - provision /etc/grafana/provisioning (fleet bind: grafana-provisioning/)
#   - user     uid 472 (= upstream image default; volume stays chown-free)
{
  pkgs,
  lib,
}: let
  version = pkgs.grafana.version;

  # /usr/share/grafana layout the upstream image and every provisioning
  # tutorial assume. nixpkgs installs share/grafana beside bin.
  grafanaPkg = pkgs.runCommand "grafana-img-${version}" {} ''
    mkdir -p $out/usr/share/grafana/bin $out/etc/grafana $out/bin
    cp -rL ${pkgs.grafana}/share/grafana/* $out/usr/share/grafana/
    for b in grafana grafana-cli grafana-server; do
      [ -x "${pkgs.grafana}/bin/$b" ] && \
        ln -s ${pkgs.grafana}/bin/$b $out/usr/share/grafana/bin/$b
    done
    # Upstream ships a minimal ini; grafana then layers env/CLI overrides.
    : > $out/etc/grafana/grafana.ini
    ln -s ${pkgs.grafana}/bin/grafana $out/bin/grafana
    # (self-referential nixpkgs symlinks like
    # public/app/plugins/panel/nodeGraph/README.md are dereferenced in
    # fakeRootCommands below — same walker escape class.)
  '';

  # Entrypoint: resolve homepath through the store symlinks. dockerTools
  # assembles /usr/share/grafana as symlinks into /nix/store; grafana's
  # plugin walker (fs.WalkDir + EvalSymlinks) REJECTS files that resolve
  # outside the plugin directory, so it must be pointed at the REAL tree
  # (readlink -f), where every file is plain store content.
  entrypoint = pkgs.writeScript "grafana-entrypoint" ''
    #!/bin/sh
    H=$(cd /usr/share/grafana && pwd -P)
    export GF_PATHS_HOME="$H"
    exec "$H/bin/grafana" server --homepath="$H" "$@"
  '';

  # dockerTools contents want DIRECTORY store paths (a bare file cannot
  # merge into the fakechroot /bin union).
  entrypointPkg = pkgs.runCommand "grafana-entrypoint-pkg" {} ''
    mkdir -p $out/bin
    install -m 0755 ${entrypoint} $out/bin/grafana-entrypoint
  '';

  shkit = pkgs.runCommand "grafana-shkit" {} ''
    mkdir -p $out/bin
    for app in sh env ls cp mv rm mkdir chmod chown id sleep cat echo \
               printf sed tr grep date head tail ln; do
      ln -s ${pkgs.busybox}/bin/busybox $out/bin/$app
    done
    # The fleet healthcheck is ["CMD","wget","-qO-","http://.../api/health"]
    ln -s ${pkgs.busybox}/bin/busybox $out/bin/wget
  '';

  etcFiles = pkgs.runCommand "grafana-etc" {} ''
    mkdir -p $out/etc
    cat > $out/etc/passwd <<'EOF'
root:x:0:0:root:/root:/bin/false
grafana:x:472:472:grafana:/var/lib/grafana:/bin/false
nobody:x:65534:65534:nobody:/:/bin/false
EOF
    cat > $out/etc/group <<'EOF'
root:x:0:
grafana:x:472:
nobody:x:65534:
EOF
  '';
in
pkgs.dockerTools.streamLayeredImage {
  name = "grafana";
  tag = "${version}-nix-flake";

  contents = [
    grafanaPkg
    pkgs.cacert
    shkit
    etcFiles
    entrypointPkg
  ];

  config = {
    User = "472:472";
    Entrypoint = ["/bin/grafana-entrypoint"];
    Cmd = [];
    Env = [
      "PATH=/usr/share/grafana/bin:/bin"
      # Same defaults as the upstream image — the fleet role relies on
      # these exact paths for its provisioning bind + data volume.
      "GF_PATHS_CONFIG=/etc/grafana/grafana.ini"
      "GF_PATHS_DATA=/var/lib/grafana"
      "GF_PATHS_HOME=/usr/share/grafana"
      "GF_PATHS_LOG=/var/lib/grafana/log"
      "GF_PATHS_PLUGINS=/var/lib/grafana/plugins"
      "GF_PATHS_PROVISIONING=/etc/grafana/provisioning"
      "SSL_CERT_FILE=/etc/ssl/certs/ca-bundle.crt"
      "SSL_CERT_DIR=/etc/ssl/certs"
    ];
    WorkingDir = "/usr/share/grafana";
    ExposedPorts = {
      "3000/tcp" = {};
    };
  };

  fakeRootCommands = ''
    # Materialize the grafana tree as REAL files. dockerTools assembles
    # /usr/share/grafana as per-file symlinks into /nix/store; grafana's
    # plugin walker (fs.WalkDir + EvalSymlinks) REJECTS files that resolve
    # outside the plugin directory and refuses to boot. Dereference every
    # symlink into the customisation layer (self-links resolve fine here —
    # /nix/store is mounted in the fakechroot sandbox).
    find usr/share/grafana -type l | while read -r f; do
      if cp -L -- "$f" "$f.tmp" 2>/dev/null; then
        mv "$f.tmp" "$f"
      else
        rm -f "$f"
      fi
    done
    mkdir -p var/lib/grafana var/lib/grafana/log var/lib/grafana/plugins \
             etc/grafana/provisioning tmp
    chmod 1777 tmp   # plugin installer writes temp zips here (Grafana 13)
    chown -R 472:472 var/lib
    cat etc/passwd > etc/passwd.tmp && rm -f etc/passwd \
      && mv etc/passwd.tmp etc/passwd && chmod 0444 etc/passwd
    cat etc/group > etc/group.tmp && rm -f etc/group \
      && mv etc/group.tmp etc/group && chmod 0444 etc/group
  '';
  enableFakechroot = true;

  maxLayers = 30;
}
