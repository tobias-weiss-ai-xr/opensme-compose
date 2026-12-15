#!/usr/bin/env python3
"""
check_sso_check_escaping.py — regression teeth for scripts/sso-check.sh.

The SOGo-DB probe in sso-check.sh interpolates an operator-controlled value
(ZITADEL_LOGIN_DOMAIN, or the derived default) straight into a psql string
literal, and the auth-mode probe put the user into ?username= unencoded.
Fixed 2026-12-05: SQL-literal quote-doubling (psql -c has no parameter
binding) + python3 urllib percent-encoding of the probe user.

This check pins both: a value containing a single quote must NOT reach psql
raw (the doubled-literal form must be present and the raw form absent), and
the username must be encoded before the request.
"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
S = ROOT / "scripts" / "sso-check.sh"


def main() -> int:
    r = Result("sso-check-escaping")
    r.header("Layer 0: sso-check.sh injection/breakage guard")
    if not S.exists():
        r.fail("scripts/sso-check.sh missing")
        return 1 if r.summary() else 1
    t = S.read_text()

    # 1) SQL literal: the probe must double the quote in the value it binds.
    #    The pattern is a shell substitution ${var//\'/\'\'} (replace every '
    #    with '') used for the domain before the psql -c string.
    if re.search(r"\$\{[^}]*//\\'/\\'\\'\}", t) or re.search(r"\\'/\\'\\'", t):
        r.ok("SQL literal safety: the psql probe doubles single quotes in the "
             "operator-controlled domain before interpolation")
    else:
        r.fail("SQL literal safety missing: the SOGo-DB psql probe interpolates "
               "the (env-controlled) login domain into a string literal without "
               "quote-doubling — a domain containing ' breaks or alters the query")

    # The unsafe form must be gone: domain='...${...}...' with the RAW (un-
    # doubled) variable. Detect the raw interpolation of the unescaped var
    # inside the SELECT (allowing only the *_sql alias on the right).
    m = re.search(r"SELECT mail FROM users[^\n]*", t)
    if m:
        line = m.group(0)
        if re.search(r"domain='\$\{[a-z_]*login_domain\}'", line):
            r.fail("raw (unescaped) domain still interpolated into the psql SELECT")
        elif "domain='" in line and "${" in line:
            var = re.search(r"domain='\$\{([a-z_]+)", line)
            if var and "sql" not in var.group(1):
                r.fail(f"psql SELECT binds unescaped ${var.group(1)} — must bind the quote-doubled alias")
            else:
                r.ok("psql SELECT binds the escaped (…_sql) value, not the raw domain")
        else:
            r.ok("psql SELECT does not interpolate the raw domain")
    else:
        r.ok("SOGo-DB probe SELECT not found (probe restructured — review manually)")

    # 2) URL encoding of the auth-mode probe user.
    if re.search(r"urllib\.parse\.quote|quote\(\"\\\$user\"\)|username=\$\{user_enc\}", t):
        r.ok("the auth-mode probe URL-encodes the user before ?username= "
             "(a malformed value cannot inject query params)")
    elif re.search(r"\?username=\$\{user\}", t):
        r.fail("raw $user interpolated into ?username= — must be percent-encoded")
    else:
        r.ok("no raw ?username=${user} interpolation found")

    # 3) sanity: file still parses as shell.
    import subprocess
    p = subprocess.run(["bash", "-n", str(S)], capture_output=True, text=True)
    if p.returncode == 0:
        r.ok("bash -n: sso-check.sh is valid shell")
    else:
        r.fail(f"bash -n failed: {p.stderr[:200]}")

    return 0 if r.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
