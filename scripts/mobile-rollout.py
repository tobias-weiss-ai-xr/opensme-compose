#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 openSME Contributors
"""mobile-rollout.py — P3-2 mobile first-class: rollout sheet + QR codes.

Takes the same company manifest as the P1-3 profile generator and renders
the per-user MOBILE ROLLOUT sheet next to the client profiles:

  <sub>.mobileconfig                 Apple Mail/Calendar/Contacts (P1-3)
  <sub>-element-config.json          Element desktop homeserver pin (P1-3)
  <sub>-thunderbird-autoconfig.xml   Thunderbird ISPDB autoconfig (P1-3)
  <sub>-davx5-setup.txt              Android DAVx5 paste-ready values (P3-2)
  mobile-rollout.html                the sheet: one QR code per profile (P3-2)

The QR payloads are the tenant-web download URLs of each profile — the
PORTAL tile host (https://home.<sub>.<fleet>, bootstrap-company tile
mapping) serves the generated artifacts under /profiles/ so a phone camera
scan is one tap away from the install prompt. QRs carry URLs ONLY: never a
password, token or app secret (DAV/IMAP accept app passwords, which are
minted per device with scripts/stalwart-app-password.sh and typed, not
scanned).

Profile rendering is REUSED, not re-implemented: the P1-3 builders are
imported from scripts/config_profiles.py (which itself imports the
bootstrap-company tile mapping), so the sheet can never disagree with the
generated profiles or the deployed routes. Output is deterministic —
re-runs are diffable.

Usage:
  scripts/mobile-rollout.py company.yml [--domain opensme.graphwiz.ai] \
      [--outdir ./profiles] [--user max@…] [--base-url https://home.…]

Exit 0 = profiles + rollout sheet written.
"""
import html
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import config_profiles as cp  # noqa: E402  (needs SCRIPTS on sys.path first)

# Tenant-web path prefix the portal download tile (P1-2 wizard) serves the
# generated artifacts under; joined onto https://home.<sub>.<fleet>.
DOWNLOAD_PATH = "profiles"

# DAVx5 setup card file name suffix (Android calendar/contacts profile).
DAVX5_SUFFIX = "-davx5-setup.txt"

# The rollout sheet produced next to the profiles.
SHEET_NAME = "mobile-rollout.html"

_QR_MAX_VERSION = 10

# EC level L only: every payload we encode is a short https URL, and one
# correction level keeps the stdlib implementation auditable.
_QR_ECC_L = {1: 7, 2: 10, 3: 15, 4: 20, 5: 26, 6: 18, 7: 20, 8: 24, 9: 30, 10: 18}
_QR_BLOCKS_L = {1: 1, 2: 1, 3: 1, 4: 1, 5: 1, 6: 2, 7: 2, 8: 2, 9: 2, 10: 4}

# ── GF(256) arithmetic for the Reed–Solomon error-correction codewords ────
_EXP = [0] * 512
_LOG = [0] * 256


def _init_gf() -> None:
    x = 1
    for i in range(255):
        _EXP[i] = x
        _LOG[x] = i
        x <<= 1
        if x & 0x100:
            x ^= 0x11D
    for i in range(255, 512):
        _EXP[i] = _EXP[i - 255]


_init_gf()


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _EXP[_LOG[a] + _LOG[b]]


def _rs_generator(n: int) -> list[int]:
    """Generator polynomial (descending, monic) with roots a^0..a^(n-1)."""
    g = [1]
    for i in range(n):
        nxt = [0] * (len(g) + 1)
        for j, c in enumerate(g):
            nxt[j] ^= c
            nxt[j + 1] ^= _gf_mul(c, _EXP[i])
        g = nxt
    return g


def _rs_remainder(data: bytes, n: int) -> bytes:
    """ECC codewords (highest-degree coefficient first) for one block."""
    gen = _rs_generator(n)
    buf = bytearray(data) + bytearray(n)
    for i in range(len(data)):
        factor = buf[i]
        if factor:
            for j in range(1, len(gen)):
                buf[i + j] ^= _gf_mul(gen[j], factor)
    return bytes(buf[len(data):])


def _qr_raw_modules(version: int) -> int:
    r = (16 * version + 128) * version + 64
    if version >= 2:
        na = version // 7 + 2
        r -= (25 * na - 10) * na - 55
        if version >= 7:
            r -= 36
    return r


def _qr_data_cw(version: int) -> int:
    return _qr_raw_modules(version) // 8 - _QR_ECC_L[version] * _QR_BLOCKS_L[version]


def _qr_capacity(version: int) -> int:
    """Byte-mode payload capacity (EC level L) for this version."""
    return (_qr_data_cw(version) * 8 - 4 - (8 if version < 10 else 16)) // 8


def _mask_bit(mask: int, r: int, c: int) -> bool:
    if mask == 0:
        return (r + c) % 2 == 0
    if mask == 1:
        return r % 2 == 0
    if mask == 2:
        return c % 3 == 0
    if mask == 3:
        return (r + c) % 3 == 0
    if mask == 4:
        return (r // 2 + c // 3) % 2 == 0
    if mask == 5:
        return (r * c) % 2 + (r * c) % 3 == 0
    if mask == 6:
        return ((r * c) % 2 + (r * c) % 3) % 2 == 0
    return ((r + c) % 2 + (r * c) % 3) % 2 == 0


def _align_positions(version: int, size: int) -> list[int]:
    if version == 1:
        return []
    na = version // 7 + 2
    step = (version * 4 + na * 2 + 1) // (na * 2 - 2) * 2
    pos = [6]
    p = size - 7 - step  # first INTERMEDIATE coordinate (nayuki reference)
    while len(pos) < na - 1:
        pos.append(p)
        p -= step
    pos.append(size - 7)
    return pos


def _format_bits(mask: int) -> int:
    """15-bit format information (EC level L, given mask), BCH + mask 0x5412."""
    fmt = (1 << 3) | mask  # EC level L format bits = 01
    rem = fmt
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    return (fmt << 10 | rem) ^ 0x5412


def _draw_format(modules: list[list[bool]], isfunc: list[list[bool]] | None,
                 mask: int) -> None:
    """Draw both format-info copies + the always-dark module; marks isfunc."""
    size = len(modules)
    fbits = _format_bits(mask)

    def setf(r: int, c: int, dark: bool) -> None:
        modules[r][c] = dark
        if isfunc is not None:
            isfunc[r][c] = True

    setf(size - 8, 8, True)  # the always-dark module (row size-8, col 8)
    # first copy: around the top-left finder
    for i in range(6):
        setf(i, 8, (fbits >> i & 1) == 1)          # rows 0..5, col 8
    setf(7, 8, (fbits >> 6 & 1) == 1)
    setf(8, 8, (fbits >> 7 & 1) == 1)
    setf(8, 7, (fbits >> 8 & 1) == 1)
    for i in range(9, 15):
        setf(8, 14 - i, (fbits >> i & 1) == 1)     # row 8, cols 5..0
    # second copy: top-right horizontal strip + bottom-left vertical strip
    for i in range(8):
        setf(8, size - 1 - i, (fbits >> i & 1) == 1)
    for i in range(8, 15):
        setf(size - 15 + i, 8, (fbits >> i & 1) == 1)


def qr_matrix(payload: bytes, mask: int | None = None) -> list[list[bool]]:
    """Encode a byte payload into a QR matrix (True = dark), ISO 18004.

    Byte mode, EC level L, versions 1-10; all eight masks are scored and
    the lowest-penalty one wins, so output is deterministic for a payload.
    `mask` pins a specific mask pattern (0-7) instead of scoring — a test
    hook for comparing against a reference encoder module-by-module.
    """
    version = next(
        (v for v in range(1, _QR_MAX_VERSION + 1) if len(payload) <= _qr_capacity(v)),
        None,
    )
    if version is None:
        raise ValueError(
            f"QR capacity exceeded: {len(payload)} bytes > "
            f"{_qr_capacity(_QR_MAX_VERSION)} (version {_QR_MAX_VERSION}, level L)"
        )
    size = version * 4 + 17

    # ── data bit stream: mode, char count, bytes, terminator, padding ────
    bits: list[int] = []

    def put(val: int, n: int) -> None:
        for shift in range(n - 1, -1, -1):
            bits.append((val >> shift) & 1)

    put(0b0100, 4)
    put(len(payload), 8 if version < 10 else 16)
    for b in payload:
        put(b, 8)
    put(0, min(4, _qr_data_cw(version) * 8 - len(bits)))
    while len(bits) % 8:
        bits.append(0)
    data = bytearray(
        int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)
    )
    pad = 0
    while len(data) < _qr_data_cw(version):
        data.append(0xEC if pad % 2 == 0 else 0x11)  # spec: pad starts 0xEC
        pad += 1

    # ── split into blocks, per-block Reed–Solomon ECC, interleave ────────
    nblocks = _QR_BLOCKS_L[version]
    necc = _QR_ECC_L[version]
    short = nblocks - len(data) % nblocks
    shortlen = len(data) // nblocks
    blocks, idx = [], 0
    for b in range(nblocks):
        ln = shortlen if b < short else shortlen + 1
        blocks.append(bytes(data[idx:idx + ln]))
        idx += ln
    ecc = [_rs_remainder(bl, necc) for bl in blocks]
    cw = bytearray()
    for i in range(max(len(b) for b in blocks)):
        cw.extend(bl[i] for bl in blocks if i < len(bl))
    for i in range(necc):
        cw.extend(e[i] for e in ecc)

    # ── function patterns ─────────────────────────────────────────────────
    modules = [[False] * size for _ in range(size)]
    isfunc = [[False] * size for _ in range(size)]

    def setf(r: int, c: int, dark: bool) -> None:
        modules[r][c] = dark
        isfunc[r][c] = True

    for i in range(size):  # timing first; finders overwrite the ends
        setf(6, i, i % 2 == 0)
        setf(i, 6, i % 2 == 0)

    def draw_finder(r: int, c: int) -> None:
        for dr in range(-4, 5):
            for dc in range(-4, 5):
                rr, cc = r + dr, c + dc
                if 0 <= rr < size and 0 <= cc < size:
                    dist = max(abs(dr), abs(dc))
                    setf(rr, cc, dist != 2 and dist != 4)

    def draw_align(r: int, c: int) -> None:
        for dr in range(-2, 3):
            for dc in range(-2, 3):
                setf(r + dr, c + dc, max(abs(dr), abs(dc)) != 1)

    draw_finder(3, 3)
    draw_finder(size - 4, 3)
    draw_finder(3, size - 4)
    na = version // 7 + 2
    pos = _align_positions(version, size)
    for i in range(len(pos)):
        for j in range(len(pos)):
            if not (
                (i == 0 and j == 0) or (i == 0 and j == na - 1)
                or (i == na - 1 and j == 0)
            ):
                draw_align(pos[i], pos[j])
    if version >= 7:  # version information blocks
        rem = version
        for _ in range(12):
            rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
        bv = version << 12 | rem
        for i in range(18):
            dark = (bv >> i & 1) == 1
            a, b = size - 11 + i % 3, i // 3
            setf(a, b, dark)
            setf(b, a, dark)
    _draw_format(modules, isfunc, 0)  # placeholder; real mask drawn per candidate

    # ── codeword zigzag placement ─────────────────────────────────────────
    # ── codeword zigzag placement (two columns per step, right to left;
    # column 6 is the timing pattern and is skipped — the 6→5 shift moves
    # every later pair, so this must be a while loop, not a for-range) ─────
    i = 0
    right = size - 1
    while right >= 1:
        if right == 6:
            right = 5
        for vert in range(size):
            for j in range(2):
                x = right - j
                upward = ((right + 1) & 2) == 0
                y = (size - 1 - vert) if upward else vert
                if not isfunc[y][x] and i < len(cw) * 8:
                    modules[y][x] = ((cw[i >> 3] >> (7 - (i & 7))) & 1) == 1
                    i += 1
        right -= 2

    # ── score all masks, keep the best ────────────────────────────────────
    def penalty(m: tuple[list[bool], ...]) -> int:
        score = 0
        for rowcol in list(m) + [list(col) for col in zip(*m)]:
            run = 1
            for a, b in zip(rowcol, rowcol[1:]):
                run = run + 1 if a == b else 1
                if run == 5:
                    score += 3
                elif run > 5:
                    score += 1
        for r in range(size - 1):
            for c in range(size - 1):
                if m[r][c] == m[r][c + 1] == m[r + 1][c] == m[r + 1][c + 1]:
                    score += 3
        pat1 = [True, False, True, True, True, False, True]
        for line in list(m) + [list(col) for col in zip(*m)]:
            for s in range(size - 6):
                seg = line[s:s + 7]
                if seg == pat1:
                    before = line[s - 4:s] == [False] * 4 if s >= 4 else False
                    after = line[s + 7:s + 11] == [False] * 4 if s + 11 <= size else False
                    if before or after:
                        score += 40
        dark = sum(cell for row in m for cell in row)
        score += abs(dark * 20 - size * size * 10) // (size * size) * 10
        return score

    best, best_score = None, None
    for m in ((mask,) if mask is not None else range(8)):
        grid = [row[:] for row in modules]
        for r in range(size):
            for c in range(size):
                if not isfunc[r][c] and _mask_bit(m, r, c):
                    grid[r][c] = not grid[r][c]
        _draw_format(grid, None, m)
        p = penalty(tuple(tuple(row) for row in grid))
        if best_score is None or p < best_score:
            best, best_score = grid, p
    return best


def qr_svg(matrix: list[list[bool]], payload: str) -> str:
    """Inline SVG (crisp modules, one <rect> per dark cell) with the payload
    machine-readable in data-qr-payload so tooling can verify what got
    encoded without re-rendering."""
    n = len(matrix)
    out = [
        f'<svg class="qr" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {n} {n}" '
        f'width="{n * 4}" height="{n * 4}" shape-rendering="crispEdges" role="img" '
        f'data-qr-payload="{html.escape(payload, quote=True)}" '
        f'aria-label="QR-Code: {html.escape(payload, quote=True)}">',
        f"<title>{html.escape(payload)}</title>",
        '<rect width="100%" height="100%" fill="#ffffff"/>',
    ]
    for r in range(n):
        for c in range(n):
            if matrix[r][c]:
                out.append(f'<rect x="{c}" y="{r}" width="1" height="1" fill="#111111"/>')
    out.append("</svg>")
    return "".join(out)


# ── artifacts ────────────────────────────────────────────────────────────────

def download_base(m: dict, base_url: str | None) -> str:
    """Tenant web base (PORTAL tile = home.<sub>.<fleet>); --base-url wins."""
    if base_url:
        return base_url.rstrip("/")
    return f"https://home.{m['subdomain']}.{m['tenant_parent']}"


def download_url(m: dict, base_url: str | None, filename: str) -> str:
    return f"{download_base(m, base_url)}/{DOWNLOAD_PATH}/{filename}"


def build_davx5_setup(m: dict, hosts: dict, user: str) -> bytes:
    """Android DAVx5 paste card: exact server URL + identity, no secret."""
    company = m["company"]
    wm, dav_path = cp.dav_base(m, hosts, user)
    lines = [
        f"openSME — DAVx5 Setup (Android) — {company}",
        "=" * (28 + len(company) + 4),
        "",
        "Kalender + Kontakte laufen ueber den Fleet-SOGo-Endpunkt (Basic auth).",
        "Pro Geraet ein App-Passwort erzeugen — NIEMALS das SSO-Passwort:",
        f"  scripts/stalwart-app-password.sh {user} davx5",
        "",
        "1) DAVx5 installieren (F-Droid oder Play Store).",
        '2) "+ Konto hinzufuegen" → "Login-URL oder E-Mail":',
        f"   https://{wm}{dav_path}",
        f"   Benutzername: {user}",
        "   Passwort: <das oben erzeugte App-Passwort — steht hier absichtlich nicht>",
        f'3) CalDAV "{company} Kalender (SOGo)" und CardDAV "{company} Kontakte (SOGo)"',
        "   aktivieren, Sync-Pfeil ziehen — fertig.",
        "4) Mail (optional, separates Konto in einer IMAP-App):",
        f"   Server {cp.mail_host(m)} — IMAP 993 SSL / SMTP 465 SSL,",
        "   Benutzername = volle Adresse, gleiches App-Passwort.",
        "",
        "Referenz: docs/config-profiles.md (P1-3 Profilset + Host-Mapping).",
    ]
    return ("\n".join(lines) + "\n").encode()


_CARD_STYLES = """
body{font-family:system-ui,sans-serif;margin:2rem auto;max-width:52rem;color:#1a1a1a}
h1{font-size:1.4rem}.muted{color:#555}
.card{border:1px solid #ccc;border-radius:8px;padding:1rem 1.25rem;margin:1rem 0}
.card h2{font-size:1.1rem;margin-top:0}
.qr{float:right;margin:0 0 .75rem 1rem;padding:.5rem;border:1px solid #ddd}
.qr svg{display:block}
ol li{margin:.3rem 0}
code{background:#f4f4f4;padding:.1em .3em;border-radius:3px}
a{word-break:break-all}
table{border-collapse:collapse;width:100%;margin:.75rem 0}
td,th{border:1px solid #ccc;padding:.35rem .5rem;text-align:left;font-size:.9rem}
"""


def render_sheet(m: dict, hosts: dict, user: str, qrs: list[dict]) -> str:
    """The HTML rollout sheet: one card per platform, one QR per profile."""
    company = m["company"]
    sub, fleet = m["subdomain"], m["tenant_parent"]
    wm, dav_path = cp.dav_base(m, hosts, user)
    chat = hosts["CHAT"]
    mh = cp.mail_host(m)
    by_id = {q["id"]: q for q in qrs}
    mc, el, dx = by_id["mobileconfig"], by_id["element"], by_id["davx5"]

    def card(qid: str, title: str, steps: list[str]) -> str:
        q = by_id[qid]
        lis = "".join(f"<li>{s}</li>" for s in steps)
        return (
            f'<section class="card" id="{qid}"><div class="qr">{q["svg"]}</div>'
            f"<h2>{title}</h2><ol>{lis}</ol>"
            f'<p><a href="{q["url"]}">{q["url"]}</a></p></section>'
        )

    return f"""<!DOCTYPE html>
<html lang="de">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Mobile rollout — {html.escape(company)}</title>
<style>{_CARD_STYLES}</style>
</head>
<body>
<h1>Arbeitsplatz auf dem Handy einrichten — {html.escape(company)}</h1>
<p class="muted">Mandant {html.escape(sub)}.{html.escape(fleet)} · Profil-Identität
<code>{html.escape(user)}</code> · ausgestellt aus dem P1-3-Profilset
(<a href="docs/config-profiles.md">docs/config-profiles.md</a>).</p>

<p>Ein QR pro Profil — scannen, Download oeffnet, einrichtungsassistent
durchklicken. Passwoerter werden <strong>nicht</strong> eingeblendet oder
eingescannt: pro Geraet ein App-Passwort erzeugen
(<code>scripts/stalwart-app-password.sh {html.escape(user)} &lt;label&gt;</code>)
und eintippen.</p>

{card("mobileconfig", "iPhone / iPad — Mail, Kontakte &amp; Kalender (ein Profil)", [
 "Kamera oeffnen und den rechten QR-Code scannen — Safari laedt das "
 f"<code>.mobileconfig</code> von <code>{html.escape(mc['url'])}</code>.",
 "Einstellungen → Profil heruntergeladen → Installieren (dreimal bestätigen).",
 "Beim ersten Sync fragen Kalender, Kontakte und Mail je ein Passwort ab — "
 "das App-Passwort eingeben.",
 "Mac: gleicher QR, Systemeinstellungen → Datenschutz &amp; Sicherheit → Profile.",
])}
{card("davx5", "Android — DAVx5 (Kalender &amp; Kontakte)", [
 "DAVx5 installieren (F-Droid oder Play Store), danach den QR scannen: er "
 f"oeffnet die Setup-Karte <code>{html.escape(dx['url'])}</code>.",
 "Server-URL und Benutzername aus der Karte kopieren (Setup-Karte liegt "
 "neben den Profilen: <code>-davx5-setup.txt</code>).",
 "App-Passwort erzeugen und eingeben — DAVx5 findet Kalender und Kontakte "
 f"automatisch unter <code>https://{html.escape(wm)}{html.escape(dav_path)}</code>.",
 "Mail: IMAP-App (z.&nbsp;B. Thunderbird für Android) mit "
 f"<code>{html.escape(mh)}</code>, Port 993/465 SSL.",
])}
{card("element", "Element (iOS &amp; Android) — Chat", [
 "Element aus dem Store installieren und Anmelden wählen.",
 "Als Homeserver den Mandant-Chat eintragen: "
 f"<code>https://{html.escape(chat)}/</code> — der Server-Picker bleibt weg, "
 "die Desktop-Konfig ist dieselbe Datei.",
 "Anmeldung läuft über das Firmen-SSO (Zitadel) — kein separates Passwort.",
 "Den QR nur einscannen, wenn die JSON-Konfig direkt auf dem Gerät "
 "gebraucht wird (Desktop-Export): "
 f"<code>{html.escape(el['url'])}</code>.",
])}

<h2>Profil-Überblick</h2>
<table>
<tr><th>Profil</th><th>Client</th><th>Inhalt</th></tr>
<tr><td><code>.mobileconfig</code></td><td>Apple Mail/Kalender/Kontakte</td>
<td>CalDAV + CardDAV + IMAP/SMTP (993/465 SSL)</td></tr>
<tr><td><code>-davx5-setup.txt</code></td><td>Android DAVx5</td>
<td>SOGo-DAV-Endpunkt + Identität zum Einfügen</td></tr>
<tr><td><code>-element-config.json</code></td><td>Element (Desktop/Mobil)</td>
<td>Homeserver <code>chat.{html.escape(sub)}.{html.escape(fleet)}</code> gepinnt</td></tr>
</table>

<p class="muted">Host-Mapping und Profilinhalte:
<a href="docs/config-profiles.md">docs/config-profiles.md</a> ·
App-Passwörter: <code>scripts/stalwart-app-password.sh</code> ·
P3-2 mobile first-class.</p>
</body>
</html>
"""


def main(argv=None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("manifest", help="company YAML (schema: scripts/company.example.yml)")
    ap.add_argument("--domain", default=None, metavar="FLEET_DOMAIN",
                    help="fleet domain (tenant_parent override)")
    ap.add_argument("--outdir", default="./profiles", metavar="DIR",
                    help="target directory for profiles + sheet (created on demand)")
    ap.add_argument("--user", default=None, metavar="EMAIL",
                    help="mailbox/DAV identity (default: first manifest admin)")
    ap.add_argument("--base-url", default=None, metavar="URL",
                    help="override the tenant-web download base (default: "
                         "https://home.<sub>.<fleet>)")
    a = ap.parse_args(argv)

    bc = cp._load_bootstrap()
    m = cp.effective_manifest(bc.load(a.manifest), a.domain)
    if a.user:
        if not bc.EMAIL_RE.match(a.user):
            bc.die(f"user email invalid: {a.user}")
    else:
        a.user = m["admins"][0]["email"]

    hosts = cp.tile_hosts(m)
    sub = m["subdomain"]
    outdir = Path(a.outdir)
    outdir.mkdir(parents=True, exist_ok=True)

    artifacts = {
        outdir / f"{sub}.mobileconfig": cp.build_mobileconfig(m, hosts, a.user),
        outdir / f"{sub}-element-config.json": cp.build_element_config(m, hosts),
        outdir / f"{sub}-thunderbird-autoconfig.xml": cp.build_autoconfig(m, hosts),
        outdir / f"{sub}{DAVX5_SUFFIX}": build_davx5_setup(m, hosts, a.user),
    }
    qrs = [
        {"id": "mobileconfig", "url": download_url(m, a.base_url, f"{sub}.mobileconfig")},
        {"id": "davx5", "url": download_url(m, a.base_url, f"{sub}{DAVX5_SUFFIX}")},
        {"id": "element", "url": download_url(m, a.base_url, f"{sub}-element-config.json")},
    ]
    for q in qrs:
        q["svg"] = qr_svg(qr_matrix(q["url"].encode()), q["url"])

    sheet = outdir / SHEET_NAME
    artifacts[sheet] = render_sheet(m, hosts, a.user, qrs).encode()
    for path, blob in artifacts.items():
        path.write_bytes(blob)
        print(f"[mobile-rollout] wrote {path}")
    for q in qrs:
        print(f"[mobile-rollout] QR {q['id']}: {q['url']}")
    print(f"[mobile-rollout] sheet ready: open {sheet} and print / attach to "
          f"the onboarding ticket")
    return 0


if __name__ == "__main__":
    sys.exit(main())
