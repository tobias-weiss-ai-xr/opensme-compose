#!/usr/bin/env python3
"""Layer 0 pins for cloud/SSO event producers (realtime-events slice 1)."""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT  # noqa: E402

PORTAL = ROOT / "portal" / "src"


def _prod(text: str) -> str:
    """Production text: cut at the trailing test module only (a mid-file
    #[cfg(test)] re-export shim must not blind the checker)."""
    m = re.search(r"\n#\[cfg\(test\)\]\s*\n(?:pub(?:\([^)]*\))?\s+)?mod tests\b", text)
    return text[:m.start()] if m else text

# portal/src gained modules 2026-12-04; assertions must be FILE-scoped
# (a blob would let one handler's slice bleed into the next file) and
# test-truncated (unit-test fixtures must not satisfy production pins).
MAIN = [_prod(q.read_text()) for q in sorted(PORTAL.rglob("*.rs"))]
SESSION = (PORTAL / "session.rs").read_text()
LOGOUT = (PORTAL / "logout.rs").read_text()



def handler_block(src, fn: str) -> str:
    """Slice from the handler *definition*, bounded by the NEXT async fn in
    the SAME file — post-modularization, a blob slice would bleed across
    files and unit-test fixtures could satisfy production pins."""
    files = src if isinstance(src, list) else [src]
    for text in files:
        match = re.search(r"(?:pub(\([^\)]*\))? )?async fn " + re.escape(fn) + r"\b", text)
        if match is None:
            continue
        s0 = match.start()
        nxt = re.search(r"\n(?:pub(\([^\)]*\))? )?async fn ", text[s0 + 1 :])
        return text[s0 : s0 + 1 + nxt.start()] if nxt else text[s0:]
    return ""


def main() -> int:
    result = Result("event-producers")
    result.header("Layer 0: cloud and session event producers")

    def check(cond: bool, msg: str) -> None:
        (result.ok if cond else result.fail)(msg)

    cloud = {
        "handle_cloud_upload": ("cloud.uploaded", r'\{ "path": full, "name": name \}'),
        "handle_cloud_mkdir_post": ("cloud.mkdir", r'\{ "path": path \}'),
        "handle_cloud_delete_file": ("cloud.deleted", r'\{ "path": path \}'),
        "handle_cloud_share": ("cloud.shared", r'\{ "path": path, "url": url \}'),
    }
    for fn, (kind, payload) in cloud.items():
        block = handler_block(MAIN, fn)
        check(f'"{kind}",' in block and ".event_bus" in block
              and ".publish(&events::Event::new(" in block,
              f"P1 {fn} publishes {kind} via EventBus")
        check(re.search(payload, block) is not None,
              f"P2 {fn} payload carries only path/name/url metadata")
        check("events::Visibility::Recipients(vec![session.sub.clone()])" in block,
              f"P3 {fn} scopes the event to the actor")
        check("Visibility::Team" not in block,
              f"P3 {fn} never uses Team visibility")

    callback = handler_block(SESSION, "handle_callback")
    check('"session.login"' in callback and ".event_bus" in callback
          and "events::Visibility::Recipients(vec![user.sub.clone()])" in callback,
          "P4 OIDC callback publishes actor-scoped session.login")
    check(re.search(r'session\.(login|logout)[\s\S]{0,300}Visibility::Team', SESSION) is None,
          "P4 session events are never team-wide")

    check('"session.logout"' in LOGOUT
          and "session::verify_session(&config.session, &token)" in LOGOUT
          and "events::Visibility::Recipients(vec![sub.clone()])" in LOGOUT,
          "P5 logout verifies the portal session before publishing session.logout")
    check(not any(re.search(r'cloud\.(uploaded|mkdir|deleted|shared)[\s\S]{0,300}Visibility::Team', t) for t in MAIN),
          "P5 cloud events are never team-wide")
    return 0 if result.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
