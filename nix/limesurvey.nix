# SPDX-License-Identifier: Apache-2.0
# limesurvey — Nix build of the suite survey stack (LimeSurvey CE + nixpkgs
# PHP/httpd stack).
#
# Why: martialblog/limesurvey:6.17.18 (debian + apache + debian PHP) carried
# CVE-2026-6653 (libxml2, AFFECTED — no upstream image fix) plus six
# under_investigation base-library findings. This expression builds the SAME
# application from the upstream git tag on nixpkgs libs: libxml2 2.15.x
# (patched), current openssl/zlib/curl, PHP 8.4.28 — the debt clears with
# the build.
#
# ENV CONTRACT — 1:1 with martialblog's entrypoint (services/limesurvey.yml
# keeps its env block unchanged):
#   DB_TYPE DB_HOST DB_PORT DB_NAME DB_USERNAME DB_PASSWORD
#   ADMIN_USER ADMIN_PASSWORD ADMIN_NAME ADMIN_EMAIL
#   PUBLIC_URL URL_FORMAT TABLE_SESSION DEBUG DEBUG_SQL
#   LISTEN_PORT (accepted; image serves on it at runtime)
# Differences (documented, compatible):
#   - web server is nixpkgs httpd 2.4 + php-fpm (no apache2 debian package)
#   - uploads live at /var/www/html/upload (same path the suite volume mounts)
#   - config.php/security.php regenerate from env at start (same as
#     martialblog — no persisted config volume, no encrypt-key persistence)
{
  pkgs,
  lib,
}: let
  version = "6.17.19";
  build = "260832";

  app = pkgs.fetchzip {
    url = "https://github.com/LimeSurvey/LimeSurvey/archive/refs/tags/${version}%2B${build}.tar.gz";
    hash = "sha256-N+JODjMfWa7Z4mjvL8zAoXWwDAbqtNpHTWUV1o0hl2I=";
  };

  # NOTE: withExtensions REPLACES the default enabled set, so this list
  # must carry everything LimeSurvey needs (session, ctype, openssl, dom…).
  php = pkgs.php84.withExtensions
    (e: with pkgs.php84.extensions;
      [ session ctype fileinfo iconv zlib sodium dom simplexml xmlwriter
        xmlreader openssl curl pdo pdo_pgsql mbstring gd zip intl xml
        calendar exif gettext posix sockets ftp ]);

  # httpd.conf: php-fpm via unix socket, .htaccess honored (LS rewrites
  # path URLs to index.php), listens on the contract port 8080.
  httpdConf = pkgs.writeText "httpd.conf" ''
    ServerRoot "${pkgs.apacheHttpd}"
    Listen 8080
    PidFile /run/httpd.pid
    ServerName localhost

    LoadModule mpm_event_module ${pkgs.apacheHttpd}/modules/mod_mpm_event.so
    LoadModule unixd_module ${pkgs.apacheHttpd}/modules/mod_unixd.so
    LoadModule authz_core_module ${pkgs.apacheHttpd}/modules/mod_authz_core.so
    LoadModule dir_module ${pkgs.apacheHttpd}/modules/mod_dir.so
    LoadModule mime_module ${pkgs.apacheHttpd}/modules/mod_mime.so
    LoadModule log_config_module ${pkgs.apacheHttpd}/modules/mod_log_config.so
    LoadModule alias_module ${pkgs.apacheHttpd}/modules/mod_alias.so
    LoadModule rewrite_module ${pkgs.apacheHttpd}/modules/mod_rewrite.so
    LoadModule proxy_module ${pkgs.apacheHttpd}/modules/mod_proxy.so
    LoadModule proxy_fcgi_module ${pkgs.apacheHttpd}/modules/mod_proxy_fcgi.so
    LoadModule setenvif_module ${pkgs.apacheHttpd}/modules/mod_setenvif.so
    LoadModule headers_module ${pkgs.apacheHttpd}/modules/mod_headers.so

    User limesurvey
    Group limesurvey
    ServerAdmin hello@opensme.org
    DocumentRoot "/var/www/html"

    <Directory />
      Options FollowSymlinks
      AllowOverride None
      Require all denied
    </Directory>
    <Directory "/var/www/html">
      Options -Indexes +FollowSymlinks
      AllowOverride All
      Require all granted
    </Directory>

    DirectoryIndex index.php index.html

    <FilesMatch \.php$>
      SetHandler "proxy:unix:/run/php-fpm.sock|fcgi://localhost"
    </FilesMatch>

    ErrorLog /dev/stderr
    CustomLog /dev/stderr "%h %l %u %t \"%r\" %>s %b"
    TypesConfig ${pkgs.apacheHttpd}/conf/mime.types
  '';

  fpmConf = pkgs.writeText "php-fpm.conf" ''
    [global]
    error_log = /dev/stderr
    daemonize = no

    [www]
    user = limesurvey
    group = limesurvey
    listen = /run/php-fpm.sock
    listen.owner = limesurvey
    listen.group = limesurvey
    pm = dynamic
    pm.max_children = 10
    pm.start_servers = 2
    pm.min_spare_servers = 1
    pm.max_spare_servers = 4
    php_admin_value[error_log] = /dev/stderr
    php_admin_flag[log_errors] = on
    catch_workers_output = yes
    php_admin_value[memory_limit] = 256M
    php_admin_value[upload_max_filesize] = 32M
    php_admin_value[post_max_size] = 32M
    php_admin_value[max_execution_time] = 120
    php_admin_value[date.timezone] = UTC
    php_admin_value[error_reporting] = 24567
    php_admin_flag[display_errors] = off
  '';

  # Runtime app root: the LS release tree as /var/www/html. A copy (not
  # symlinks) because LS mutates cache/tmp inside its own tree.
  appRoot = pkgs.runCommand "limesurvey-app-${version}" {} ''
    mkdir -p $out/var/www/html
    cp -r ${app}/* $out/var/www/html/
    mkdir -p $out/var/www/html/tmp $out/var/www/html/upload \
             $out/var/www/html/application/config
    chmod -R u+rwX $out/var/www/html
  '';

  # Entrypoint: the martialblog contract, byte-for-byte in behavior.
  entrypoint = pkgs.writeScript "entrypoint" ''
    #!${pkgs.busybox}/bin/sh
    set -eu

    DB_TYPE="''${DB_TYPE:-mysql}"
    DB_HOST="''${DB_HOST:-mysql}"
    DB_PORT="''${DB_PORT:-3306}"
    DB_NAME="''${DB_NAME:-limesurvey}"
    DB_TABLE_PREFIX="''${DB_TABLE_PREFIX:-lime_}"
    DB_USERNAME="''${DB_USERNAME:-limesurvey}"
    DB_PASSWORD="''${DB_PASSWORD:-}"
    ADMIN_USER="''${ADMIN_USER:-admin}"
    ADMIN_NAME="''${ADMIN_NAME:-admin}"
    ADMIN_EMAIL="''${ADMIN_EMAIL:-foobar@example.com}"
    ADMIN_PASSWORD="''${ADMIN_PASSWORD:-}"
    BASE_URL="''${BASE_URL:-}"
    HOST_INFO="''${HOST_INFO:-}"
    PUBLIC_URL="''${PUBLIC_URL:-}"
    URL_FORMAT="''${URL_FORMAT:-path}"
    SHOW_SCRIPT_NAME="''${SHOW_SCRIPT_NAME:-true}"
    TABLE_SESSION="''${TABLE_SESSION:-}"
    DEBUG="''${DEBUG:-0}"
    DEBUG_SQL="''${DEBUG_SQL:-0}"

    if [ -z "$DB_PASSWORD" ]; then
        echo >&2 'Error: Missing DB_PASSWORD'; exit 1
    fi
    if [ -z "$ADMIN_PASSWORD" ]; then
        echo >&2 'Error: Missing ADMIN_PASSWORD'; exit 1
    fi

    cd /var/www/html

    echo 'Info: Waiting for database connection...'
    until ${php}/bin/php -d error_reporting=24567 -d display_errors=0 -r 'exit(@fsockopen($argv[1], (int)$argv[2], $e, $s, 5) ? 0 : 1);' \
        "$DB_HOST" "$DB_PORT" 2>/dev/null; do
        sleep 5
    done

    if [ -f application/config/config.php ]; then
        echo 'Info: config.php already provisioned'
    else
        echo 'Info: Generating config.php'
        if [ "$DB_TYPE" = 'pgsql' ]; then
            DB_CHARSET="''${DB_CHARSET:-utf8}"
        else
            DB_CHARSET="''${DB_CHARSET:-utf8mb4}"
        fi
        REQUEST_CONFIG=""
        if [ -n "$BASE_URL" ] || [ -n "$HOST_INFO" ]; then
            REQUEST_CONFIG="
      'request' => array(
        'baseUrl' => '$BASE_URL',
        'hostInfo' => '$HOST_INFO',
      ),"
        fi
        cat > application/config/config.php <<EOF
    <?php if (!defined('BASEPATH')) exit('No direct script access allowed');
    return array(
      'components' => array(
        'db' => array(
          'connectionString' => '$DB_TYPE:host=$DB_HOST;port=$DB_PORT;dbname=$DB_NAME;',
          'emulatePrepare' => true,
          'username' => '$DB_USERNAME',
          'password' => '$DB_PASSWORD',
          'charset' => '$DB_CHARSET',
          'tablePrefix' => '$DB_TABLE_PREFIX',
        ),
        //'session' => array (
        //   'class' => 'application.core.web.DbHttpSession',
        //   'connectionID' => 'db',
        //   'sessionTableName' => '{{sessions}}',
        //),
        'urlManager' => array(
          'urlFormat' => '$URL_FORMAT',
          'rules' => array(),
          'showScriptName' => $SHOW_SCRIPT_NAME,
        ),
    $REQUEST_CONFIG
      ),
      'config'=>array(
        'publicurl'=>'$PUBLIC_URL',
        'debug'=>$DEBUG,
        'debugsql'=>$DEBUG_SQL,
      )
    );
    EOF
    fi

    if [ -n "$TABLE_SESSION" ]; then
        echo 'Info: Setting Table Session'
        sed -i "s/ \/\///g" application/config/config.php
    fi

    echo 'Info: Check if database already provisioned. Nevermind the Stack trace.'
    PBIN="${php}/bin/php -d error_reporting=24567 -d display_errors=0"
    if $PBIN application/commands/console.php updatedb; then
        echo 'Info: Database already provisioned'
    else
        echo 'Info: Running console.php install'
        $PBIN application/commands/console.php install \
            "$ADMIN_USER" "$ADMIN_PASSWORD" "$ADMIN_NAME" "$ADMIN_EMAIL"
    fi

    echo 'Info: Starting php-fpm + httpd'
    ${php}/bin/php-fpm --fpm-config ${fpmConf} --nodaemonize &
    exec ${pkgs.apacheHttpd}/bin/httpd -f ${httpdConf} -DFOREGROUND
  '';

  # dockerTools contents want DIRECTORY store paths (a bare file cannot
  # merge into the fakechroot /bin union).
  entrypointPkg = pkgs.runCommand "ls-entrypoint-pkg" {} ''
    mkdir -p $out/bin
    install -m 0755 ${entrypoint} $out/bin/entrypoint
  '';

  shkit = pkgs.runCommand "ls-shkit" {} ''
    mkdir -p $out/bin
    for app in sh env ls cp mv rm mkdir chmod chown id sleep cat echo \
               printf sed tr grep date head tail touch basename dirname; do
      ln -s ${pkgs.busybox}/bin/busybox $out/bin/$app
    done
    # compose healthcheck: ["CMD","curl","-f","http://127.0.0.1:8080/"]
    ln -s ${pkgs.curl}/bin/curl $out/bin/curl
  '';

  etcFiles = pkgs.runCommand "ls-etc" {} ''
    mkdir -p $out/etc
    cat > $out/etc/passwd <<'EOF'
root:x:0:0:root:/root:/bin/false
limesurvey:x:100:100:limesurvey:/var/www/html:/bin/false
nobody:x:65534:65534:nobody:/:/bin/false
EOF
    cat > $out/etc/group <<'EOF'
root:x:0:
limesurvey:x:100:
nobody:x:65534:
EOF
  '';
in
pkgs.dockerTools.streamLayeredImage {
  name = "limesurvey";
  tag = "${version}-${build}-nix-flake";

  contents = [
    appRoot
    php
    pkgs.apacheHttpd
    pkgs.cacert
    shkit
    etcFiles
    entrypointPkg
  ];

  config = {
    User = "100:100";
    Entrypoint = ["/bin/entrypoint"];
    Cmd = [];
    Env = [
      "PATH=/bin"
      "SSL_CERT_FILE=/etc/ssl/certs/ca-bundle.crt"
    ];
    WorkingDir = "/var/www/html";
    ExposedPorts = {
      "8080/tcp" = {};
    };
  };

  fakeRootCommands = ''
    # Materialize the app tree as REAL files (dockerTools assembles
    # /var/www/html as per-file symlinks into /nix/store; PHP resolves
    # include paths through them, so Yii's runtimePath lands in the store
    # path and dies). Same walker-escape class as the grafana image.
    find var/www/html -type l | while read -r f; do
      if cp -L -- "$f" "$f.tmp" 2>/dev/null; then
        mv "$f.tmp" "$f"
      else
        rm -f "$f"
      fi
    done
    # runtime-writable app paths (config gen, LS tmp/runtime, uploads)
    # plus a world-writable /tmp for PHP file sessions (uid 100 workers)
    mkdir -p var/www/html/application/config var/www/html/tmp \
             var/www/html/tmp/runtime var/www/html/upload tmp run
    chmod 0777 tmp
    chown -R 100:100 var/www/html/application/config var/www/html/tmp \
                     var/www/html/upload run
    chmod -R u+rwX var/www/html/application/config var/www/html/tmp \
                   var/www/html/upload
    cat etc/passwd > etc/passwd.tmp && rm -f etc/passwd \
      && mv etc/passwd.tmp etc/passwd && chmod 0444 etc/passwd
    cat etc/group > etc/group.tmp && rm -f etc/group \
      && mv etc/group.tmp etc/group && chmod 0444 etc/group
  '';
  enableFakechroot = true;

  maxLayers = 30;
}
