# opensme/paperless-ngx — upstream paperless-ngx image with the django-allauth
# generic OIDC provider app enabled.
#
# WHY THIS EXISTS (2026-11-01): paperless-ngx (3.3.4 at discovery,
# rebased onto 3.5.1 2026-11-30) ships allauth (account,
# socialaccount, mfa, headless) and reads PAPERLESS_SOCIALACCOUNT_PROVIDERS,
# but its INSTALLED_APPS does NOT include allauth.socialaccount.providers.openid_connect.
# In allauth ≥65 the provider registry is populated only from INSTALLED_APPS
# app modules (allauth/socialaccount/providers/registry.py `load()`), so with
# the stock image the registry is empty, /accounts/oidc/... resolves to a base
# route and SSO is dead (discovered live: 302→login until the provider class
# was registered). There is no env hook in paperless settings.py to add apps,
# so we patch INSTALLED_APPS at image build time — one line, upstream-following.
#
# Pin the upstream tag explicitly: SSO depends on the allauth wiring of a
# specific paperless release; :latest moves under us.
#
# Build:  make paperless-oidc-image
#         (CI builds+pushes this as
#          ghcr.io/tobias-weiss-ai-xr/opensme-compose/paperless-ngx:3.6.2-oidc)

FROM ghcr.io/paperless-ngx/paperless-ngx:3.6.2

# Trust anchor for the OIDC backchannel: allauth fetches discovery/token/
# userinfo against https://auth.<domain> (extra_hosts -> host-gateway ->
# traefik), which serves the self-signed *.opensme.local lab wildcard. Bake
# it into the SYSTEM bundle (update-ca-certificates) so requests' default
# verify path trusts lab AND public CAs — a REQUESTS_CA_BUNDLE override
# would REPLACE the bundle and break Let's-Encrypt deployments.
# BuildKit named context (see make paperless-oidc-image) pulls the committed
# fixture in without widening the build context. Rotation: regenerate via
# scripts/gen-lab-cert.sh, then REBUILD this image.
COPY --from=lab-ca selfsigned.crt /usr/local/share/ca-certificates/opensme-lab.crt
RUN update-ca-certificates

# requests/urllib3 DEFAULT to certifi's bundle and IGNORE the system store
# (discovered live: in-container curl verified fine, gunicorn/allauth died
# with CERTIFICATE_VERIFY_FAILED). Point REQUESTS_CA_BUNDLE at a CONCATENATED
# bundle (certifi + lab) so public CAs stay trusted on ACME deployments.
RUN CERTIFI=$(python3 -c "import certifi; print(certifi.where())") \
  && cat "$CERTIFI" /usr/local/share/ca-certificates/opensme-lab.crt \
     > /usr/local/share/ca-certificates/opensme-combined.pem
ENV REQUESTS_CA_BUNDLE=/usr/local/share/ca-certificates/opensme-combined.pem \
    SSL_CERT_FILE=/usr/local/share/ca-certificates/opensme-combined.pem

# Enable the generic OIDC provider app (allauth >=65 loads providers INSTALLED_APPS).
# chr(10) avoids literal-newline escaping problems in the build shell.
RUN python3 -c "p='/usr/src/paperless/src/paperless/settings/__init__.py'; s=open(p).read(); old='    \"allauth.socialaccount\",'; new=old+chr(10)+'    \"allauth.socialaccount.providers.openid_connect\",'; assert old in s, 'anchor missing'; open(p,'w').write(s.replace(old,new,1))" && grep -n "allauth.socialaccount.providers.openid_connect" /usr/src/paperless/src/paperless/settings/__init__.py

# CVE-2026-128138 (nltk < 3.10.4, CRITICAL): bump past the upstream base
# until paperless ships 3.10.4; --no-deps keeps the pinned env untouched.
RUN pip install --no-deps --quiet nltk==3.10.4 && pip show nltk | grep -qx "Version: 3.10.4"

# E-invoice XML parser plugin (discovered live 2026-12-23: paperless-ngx 3.6
# rejects text/xml outright — "File type text/xml not supported" — so the
# paperless-intake.sh UBL/CII contract drops never got consumed). Registers
# via the paperless_ngx.parsers entrypoint group; see einvoice-xml-parser/.
COPY einvoice-xml-parser /opt/opensme-einvoice-xml-parser
RUN pip install --no-deps --quiet /opt/opensme-einvoice-xml-parser \
  && python3 -c "from importlib.metadata import entry_points; eps=[e for e in entry_points(group='paperless_ngx.parsers') if e.value.startswith('opensme_einvoice_xml')]; assert eps, 'parser entrypoint missing'; print('parser entrypoint ok:', eps[0].value)"
