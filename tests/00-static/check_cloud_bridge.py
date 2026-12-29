#!/usr/bin/env python3
"""Layer 0 pins for portal cloud-file bridge mutations (D1-D5/B3).

C1 — mkdir and path-delete routes are registered.
C2 — both routes are inside the session firewall.
C3 — handlers validate the caller path and scope the DAV client to the
     caller's per-user namespace (cloud::bridge_namespace(session.sub));
     no handler reads the unscoped config.cloud and nothing builds another
     user's DAV path (cloud.for_user) any more.
C4 — all four cloud error helpers are used (no raw upstream leaks).
C5 — the Next.js catch-all proxy forwards cookies and raw bodies.
C6 — CloudFileBrowser calls both endpoints with encoded paths.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT

MAIN = ROOT / "portal" / "src" / "main.rs"
WEB = ROOT / "portal" / "web" / "src" / "components" / "CloudFileBrowser.tsx"
PROXY = ROOT / "portal" / "web" / "src" / "app" / "api" / "[[...path]]" / "route.ts"


def fn_at(src: str, name: str) -> str:
    """Body of `fn <name>(` (sync or async) up to the next column-0 item."""
    for prefix in ("async fn ", "fn "):
        at = src.find(f"{prefix}{name}(")
        if at != -1:
            end = src.find("\n}\n", at)
            return src[at: end if end != -1 else len(src)]
    return ""


def main():
    result = Result("cloud-bridge")
    result.header("Layer 0: portal cloud-file bridge validation")
    main = "\n".join(q.read_text() for q in sorted((ROOT / "portal" / "src").rglob("*.rs")))
    web = WEB.read_text() if WEB.exists() else ""
    proxy = PROXY.read_text() if PROXY.exists() else ""

    def check(cond, msg):
        (result.ok if cond else result.fail)(msg)

    mkdir_route = '.route("/api/cloud/files/mkdir", post(handle_cloud_mkdir_post))'
    delete_route = '.route("/api/cloud/files/*path", delete(handle_cloud_delete_file))'
    check(mkdir_route in main, "C1 mkdir route registered")
    check(delete_route in main, "C1 path-delete route registered")

    firewall = main.find("session::require_session")
    for label, needle in (("mkdir", mkdir_route), ("delete", delete_route)):
        pos = main.find(needle)
        check(pos >= 0 and firewall >= 0 and pos < firewall,
              f"C2 {label} route is inside the session firewall")

    routes_src = (ROOT / "portal" / "src" / "cloud_routes.rs").read_text()
    for name in ("handle_cloud_mkdir_post", "handle_cloud_delete_file",
                 "handle_cloud_list", "handle_cloud_list_files",
                 "handle_cloud_upload", "handle_cloud_download",
                 "handle_cloud_delete", "handle_cloud_share"):
        start = routes_src.find(f"async fn {name}")
        end = routes_src.find("\n}\n", start)
        body = routes_src[start:end if end > start else start + 2400] if start >= 0 else ""
        check(bool(body), f"C3 {name} lives in cloud_routes.rs")
        check("Extension(session)" in body,
              f"C3 {name} takes the verified session")
        check("scoped_cloud(&config, &session)" in body,
              f"C3 {name} resolves its client through scoped_cloud()")
        check("config.cloud" not in body,
              f"C3 {name} never reads the unscoped cloud config")
        check("for_user(" not in body,
              f"C3 {name} never builds another user's DAV path")
    check("for_user(" not in routes_src,
          "C3 the bridge never uses the cross-user for_user() helper")
    check("fn scoped_cloud(" in routes_src
          and "cloud::bridge_namespace(&session.sub)" in routes_src,
          "C3 the resolver derives the namespace from the session subject")
    resolver = fn_at(routes_src, "scoped_cloud")
    check("if cloud::bridge_shared_root(" in resolver
          and "return Some(base.clone());" in resolver,
          "C3 the shared root is an explicit CONDITIONAL branch, not the "
          "default path (an unconditional return would unscope every user)")
    check("base.scoped_to(&namespace)" in resolver
          and resolver.index("base.scoped_to(&namespace)")
          > resolver.index("if cloud::bridge_shared_root("),
          "C3 the resolver's default path is the scoped client")
    files_src = (ROOT / "portal" / "src" / "files.rs").read_text()
    check("scoped_cloud(&config, &session)" in files_src,
          "C3 the no-JS /files picker uses the same resolver")

    for helper in ("cloud_bad", "cloud_error", "cloud_mkdir_error", "cloud_not_configured"):
        check(helper in main, f"C4 {helper} used for error mapping")

    check(all(t in proxy for t in ('"cookie"', "req.arrayBuffer()", "forwardToBackend")),
          "C5 catch-all proxy forwards cookie and raw body")
    check(all(t in web for t in ("/api/cloud/files/mkdir", "/api/cloud/files/",
                                 "encodeURIComponent")),
          "C6 browser calls mkdir and path-delete with encoded paths")

    # ── C7: tenancy primitives + documented limit (T-44x) ────────────
    cloud_src = (ROOT / "portal" / "src" / "cloud.rs").read_text()
    for needle, why in (
        ("BRIDGE_ROOT", "the namespace root constant"),
        ("bridge_namespace", "the per-subject namespace builder"),
        ("validate_namespace", "the namespace validator"),
        ("namespace_mkcol_plan", "the bottom-up MKCOL plan"),
        ("scoped_to", "the scoped client constructor"),
        ("ensure_namespace", "the lazy namespace creation"),
        ("bridge_shared_root", "the legacy opt-in flag reader"),
        ("BRIDGE_NAMESPACE_PREFIX", "the domain separator for the hash"),
    ):
        check(needle in cloud_src, f"C7 cloud.rs defines {why} ({needle})")
    scoped_body = fn_at(cloud_src, "scoped_to")
    check("validate_namespace(namespace)?" in scoped_body,
          "C7 scoped_to PROPAGATES a namespace error (validate_namespace(..)? "
          "- no unwrap_or_default fallback to the DAV root)")
    check("return Err" in fn_at(cloud_src, "validate_namespace"),
          "C7 validate_namespace returns an error for an unsafe namespace")
    for bad in ('segment == ".."', 'segment == "."'):
        check(bad in cloud_src, f"C7 validate_namespace rejects {bad!r}")
    main_rs = (ROOT / "portal" / "src" / "main.rs").read_text()
    check("CLOUD_BRIDGE_SHARED_ROOT" in main_rs and "tracing::warn!" in main_rs,
          "C7 main.rs warns at boot when the legacy shared root is on")
    env_example = (ROOT / ".env.example").read_text()
    check("CLOUD_BRIDGE_SHARED_ROOT" in env_example,
          "C7 .env.example documents the legacy flag")
    doc = (ROOT / "docs" / "opencloud.md").read_text().lower()
    for marker in ("portal-users", "cloud_bridge_shared_root", "namespace",
                   "token exchange", "service account"):
        check(marker in doc, f"C7 docs/opencloud.md documents {marker}")
    mutations = (ROOT / "tests" / "00-static" / "check_mutations.py").read_text()
    check(mutations.count("check_cloud_bridge.py") >= 2,
          "C7 two mutation teeth target this gate")
    check('"file": "portal/src/cloud_routes.rs"' in mutations,
          "C7 a tooth mutates the route scoping (behaviour, not prose)")

    ok = result.summary()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
