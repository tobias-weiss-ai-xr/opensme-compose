#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 openSME Contributors
"""
tests/00-static/check_mobile_profiles.py — Layer 0 pins for the P3-2 mobile
rollout sheet (campaign milestone "mobile first-class").

scripts/mobile-rollout.py renders the per-user rollout sheet next to the
P1-3 client profiles: the three profile artifacts PLUS the Android DAVx5
setup card and mobile-rollout.html, which embeds ONE QR code per profile.
This check generates from the same inline fixture manifest as
check_config_profiles.py and asserts

  1. the rollout renderer exits 0 and emits all THREE profiles
     (.mobileconfig, Element config, DAVx5 setup card) plus the sheet,
  2. every profile parses and carries the bootstrap-company host mapping
     (webmail tile = SOGo DAV, chat tile = Element homeserver, mail.<domain>
     IMAP/SMTP) and the fixture identity — and NO password material
     (username-only profiles; the app password is typed per device, never
     shipped),
  3. every QR embedded in the sheet DECODES (independent stdlib decoder
     below: format-info BCH check, mask from the matrix, zigzag read,
     de-interleave, Reed-Solomon syndrome check) to EXACTLY the tenant-web
     download URL of its profile, matching the card it sits in — the
     data-qr-payload attribute alone would not prove the pixels are right,
  4. the sheet references docs/config-profiles.md and gives each platform
     (iOS, Android/DAVx5, Element mobile) a 1-tap card with the direct
     download link,
  5. no secret leaks into a QR: payloads are bare https URLs — no userinfo,
     no query string, no credential-looking token.

The mutation tooth "mobile-rollout-qr-download-path-flipped" in
check_mutations.py flips the DOWNLOAD_PATH literal in
scripts/mobile-rollout.py and requires this check to go red — proving the
decode-asserts actually bite (a wrong URL inside the pixels fails even
though the sheet text still looks plausible).

Usage:  python3 tests/00-static/check_mobile_profiles.py
Exit:   0 pass, 1 fail. Wired into tests/run.py Layer 0.
"""
import json
import plistlib
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT

ROLLOUT = ROOT / "scripts" / "mobile-rollout.py"

# Same fixture manifest as tests/00-static/check_config_profiles.py — the
# P3-2 sheet must render from the same P1-3 input.
FIXTURE_MANIFEST = """\
company: Fixturwerk GmbH
subdomain: fixturwerk
tenant_parent: opensme.graphwiz.ai
admins:
  - email: admin@fixturwerk.opensme.graphwiz.ai
users:
  - email: max@fixturwerk.opensme.graphwiz.ai
    cn: Max Fixtur
"""

SUB_BASE = "fixturwerk.opensme.graphwiz.ai"
WEBMAIL = "webmail." + SUB_BASE   # bootstrap tile MAIL -> SOGo DAV host
CHAT = "chat." + SUB_BASE         # bootstrap tile CHAT -> Element homeserver
MAILHOST = "mail." + SUB_BASE     # mail.<mail_domain> (IMAP/SMTP)
USER = "admin@fixturwerk.opensme.graphwiz.ai"
PORTAL = "home." + SUB_BASE       # bootstrap tile PORTAL -> tenant web
DOMAIN_ARG = "opensme.graphwiz.ai"

# Expected QR payloads, derived HERE — never imported from the script under
# test, otherwise a flipped URL constant would grade its own homework.
EXPECT_QR = {
    "mobileconfig": f"https://{PORTAL}/profiles/fixturwerk.mobileconfig",
    "davx5": f"https://{PORTAL}/profiles/fixturwerk-davx5-setup.txt",
    "element": f"https://{PORTAL}/profiles/fixturwerk-element-config.json",
}

SECRET_MARKERS = ("password", "passwd", "token", "secret", "authorization")


# ═════════════════════════════════════════════════════════════════════════
# Independent QR decoder (ISO/IEC 18004, byte mode, EC level L, v1-10 —
# the envelope scripts/mobile-rollout.py emits). Deliberately NOT imported
# from the script under test: decoding is the teeth of this check.
# ═════════════════════════════════════════════════════════════════════════

_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i] = _x
    _GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]

_ECC_L = {1: 7, 2: 10, 3: 15, 4: 20, 5: 26, 6: 18, 7: 20, 8: 24, 9: 30, 10: 18}
_BLOCKS_L = {1: 1, 2: 1, 3: 1, 4: 1, 5: 1, 6: 2, 7: 2, 8: 2, 9: 2, 10: 4}


def _gf_mul(a: int, b: int) -> int:
    return 0 if a == 0 or b == 0 else _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _raw_modules(version: int) -> int:
    r = (16 * version + 128) * version + 64
    if version >= 2:
        na = version // 7 + 2
        r -= (25 * na - 10) * na - 55
        if version >= 7:
            r -= 36
    return r


def _align_pos(version: int, size: int) -> list[int]:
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


def decode_qr(matrix: list[list[bool]]) -> bytes:
    """Decode a QR matrix (True = dark) to its byte-mode payload.

    Raises ValueError on anything that is not a clean EC-level-L byte-mode
    QR: unreadable format info, wrong EC level, nonzero Reed-Solomon
    syndromes, wrong mode — i.e. any encoder bug this check must catch.
    """
    size = len(matrix)
    version = (size - 17) // 4
    if not (1 <= version <= 10) or size != version * 4 + 17:
        raise ValueError(f"implausible QR size {size}")

    # ── format information, second copy: bits 0..7 on row 8 (top-right
    # horizontal strip), bits 8..14 on col 8 (bottom-left vertical strip) ─
    fraw = 0
    for i in range(8):
        fraw |= (1 if matrix[8][size - 1 - i] else 0) << i
    for i in range(8, 15):
        fraw |= (1 if matrix[size - 15 + i][8] else 0) << i
    f = fraw ^ 0x5412
    data5 = (f >> 10) & 0x1F
    rem = data5
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    if (f & 0x3FF) != rem:
        raise ValueError(f"format BCH check failed: {fraw:015b}")
    if ((f >> 13) & 3) != 1:
        raise ValueError(f"EC level is not L: {(f >> 13) & 3}")
    mask = (f >> 10) & 7

    # ── function-module grid (so data cells can be told apart) ────────────
    isfunc = [[False] * size for _ in range(size)]
    for i in range(size):
        isfunc[6][i] = True
        isfunc[i][6] = True

    def mark_rect(r: int, c: int, radius: int) -> None:
        for dr in range(-radius, radius + 1):
            for dc in range(-radius, radius + 1):
                rr, cc = r + dr, c + dc
                if 0 <= rr < size and 0 <= cc < size:
                    isfunc[rr][cc] = True

    mark_rect(3, 3, 4)
    mark_rect(size - 4, 3, 4)
    mark_rect(3, size - 4, 4)
    na = version // 7 + 2
    pos = _align_pos(version, size)
    for i in range(len(pos)):
        for j in range(len(pos)):
            if not (
                (i == 0 and j == 0) or (i == 0 and j == na - 1)
                or (i == na - 1 and j == 0)
            ):
                mark_rect(pos[i], pos[j], 2)
    if version >= 7:
        for i in range(18):
            isfunc[size - 11 + i % 3][i // 3] = True
            isfunc[i // 3][size - 11 + i % 3] = True
    isfunc[size - 8][8] = True                      # dark module
    for i in range(6):                              # copy 1, vertical strip
        isfunc[i][8] = True
    isfunc[7][8] = True
    isfunc[8][8] = True
    isfunc[8][7] = True
    for i in range(9, 15):                          # copy 1, horizontal strip
        isfunc[8][14 - i] = True
    for i in range(8):                              # copy 2, horizontal strip
        isfunc[8][size - 1 - i] = True
    for i in range(8, 15):                          # copy 2, vertical strip
        isfunc[size - 15 + i][8] = True

    # ── unmask + zigzag read (two columns per step, right to left; column 6
    # is timing — the 6→5 shift must carry into later iterations, so while) ─
    total_cw = _raw_modules(version) // 8
    bits: list[int] = []
    right = size - 1
    while right >= 1:
        if right == 6:
            right = 5
        for vert in range(size):
            for j in range(2):
                xcol = right - j
                upward = ((right + 1) & 2) == 0
                y = (size - 1 - vert) if upward else vert
                if not isfunc[y][xcol]:
                    dark = matrix[y][xcol]
                    if _mask_bit(mask, y, xcol):
                        dark = not dark
                    bits.append(1 if dark else 0)
        right -= 2
    if len(bits) < total_cw * 8:
        raise ValueError(f"zigzag read only {len(bits)} bits, expected {total_cw * 8}")
    # raw modules are not a multiple of 8; the 0-7 leftover cells are unused
    cw = [
        int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, total_cw * 8, 8)
    ]

    # ── de-interleave (short data blocks first; a column-major walk over
    # data columns then over ECC columns — the exact interleave the encoder
    # and every reference implementation use, qrcode.util.create_bytes
    # included; reading consecutive chunks per block only works for 1 block)
    # ─────────────────────────────────────────────────────────────────────
    necc = _ECC_L[version]
    nblocks = _BLOCKS_L[version]
    datacw = total_cw - necc * nblocks
    short = nblocks - datacw % nblocks
    shortlen = datacw // nblocks
    blocks: list[list[int]] = [[] for _ in range(nblocks)]
    eccs: list[list[int]] = [[] for _ in range(nblocks)]
    idx = 0
    for col in range(shortlen + 1):
        for b in range(nblocks):
            if col < (shortlen if b < short else shortlen + 1):
                blocks[b].append(cw[idx])
                idx += 1
    for _col in range(necc):
        for b in range(nblocks):
            eccs[b].append(cw[idx])
            idx += 1
    if idx != len(cw):
        raise ValueError("interleave shape mismatch")

    # ── Reed-Solomon syndromes must be zero (clean encode, no errors) ─────
    data = bytearray()
    for bi, (bl, ec) in enumerate(zip(blocks, eccs)):
        full = bl + ec
        length = len(full)
        for i in range(necc):
            s = 0
            for j, c in enumerate(full):
                if c:
                    s ^= _gf_mul(c, _GF_EXP[(i * (length - 1 - j)) % 255])
            if s != 0:
                raise ValueError(f"RS syndrome nonzero (block {bi}, S[{i}]={s})")
        data.extend(bl)

    # ── byte-mode payload parse ───────────────────────────────────────────
    stream = "".join(f"{b:08b}" for b in data)
    posb = 0

    def take(n: int) -> int:
        nonlocal posb
        if posb + n > len(stream):
            raise ValueError("payload stream truncated")
        val = int(stream[posb:posb + n], 2)
        posb += n
        return val

    if take(4) != 4:
        raise ValueError("QR mode is not byte mode")
    count = take(8 if version < 10 else 16)
    return bytes(take(8) for _ in range(count))


def sheet_qr_payloads(sheet_text: str) -> dict[str, str]:
    """{card id -> payload recorded in the svg's data-qr-payload attribute}."""
    out: dict[str, str] = {}
    for chunk in re.split(r'<section class="card" id="', sheet_text)[1:]:
        cid = chunk[:chunk.index('"')]
        attr = re.search(r'data-qr-payload="([^"]*)"', chunk)
        if attr:
            out[cid] = attr.group(1)
    return out


def sheet_qr_matrix(sheet_text: str, cid: str) -> tuple[list[list[bool]], int]:
    """Decode the <rect> modules of the QR inside card `cid` into a matrix;
    returns (matrix, module size from the svg viewBox)."""
    chunk = sheet_text.split(f'<section class="card" id="{cid}"', 1)[1]
    chunk = chunk.split("</section>", 1)[0]
    svg = re.search(r"<svg class=\"qr\".*?</svg>", chunk, re.S)
    if svg is None:
        raise ValueError(f"card {cid} embeds no QR svg")
    body = svg.group(0)
    n = int(re.search(r'viewBox="0 0 (\d+) (\d+)"', body).group(1))
    grid = [[False] * n for _ in range(n)]
    for xmm, ymm in re.findall(
        r'<rect x="(\d+)" y="(\d+)" width="1" height="1"', body
    ):
        grid[int(ymm)][int(xmm)] = True
    return grid, n


def main() -> int:
    room = Result("mobile-rollout")
    room.header("Layer 0: mobile rollout sheet + QR (P3-2 mobile first-class)")

    with tempfile.TemporaryDirectory(prefix="opensme-mobile-") as td:
        manifest = Path(td) / "company-fixture.yml"
        manifest.write_text(FIXTURE_MANIFEST, encoding="utf-8")
        outdir = Path(td) / "out"

        proc = subprocess.run(
            [sys.executable, str(ROLLOUT), str(manifest),
             "--domain", DOMAIN_ARG, "--outdir", str(outdir)],
            capture_output=True, text=True, timeout=60,
        )
        (room.ok if proc.returncode == 0 else room.fail)(
            f"rollout renderer exits 0 on the fixture manifest (rc={proc.returncode})"
        )
        if proc.returncode != 0:
            room.fail(f"rollout renderer stderr: {proc.stderr.strip()[:400]}")

        # ── 1. all three profiles + the sheet render ─────────────────────
        mc_path = outdir / "fixturwerk.mobileconfig"
        el_path = outdir / "fixturwerk-element-config.json"
        dx_path = outdir / "fixturwerk-davx5-setup.txt"
        sheet_path = outdir / "mobile-rollout.html"
        for p in (mc_path, el_path, dx_path, sheet_path):
            (room.ok if p.exists() else room.fail)(f"artifact emitted: {p.name}")

        # ── 2. profile parse + host mapping + identity, no secrets ───────
        mc = {}
        try:
            mc = plistlib.loads(mc_path.read_bytes())
            ET.fromstring(mc_path.read_bytes())
            room.ok("mobileconfig parses (plistlib + xml.etree)")
        except Exception as e:
            room.fail(f"mobileconfig does not parse: {e}")
        try:
            element = json.loads(el_path.read_bytes())
            room.ok("element-config parses (json)")
        except Exception as e:
            element = {}
            room.fail(f"element-config does not parse: {e}")
        try:
            dx_text = dx_path.read_text(encoding="utf-8")
            room.ok("davx5 setup card renders")
        except Exception as e:
            dx_text = ""
            room.fail(f"davx5 setup card unreadable: {e}")

        if mc:
            payloads = {p.get("PayloadType"): p for p in mc.get("PayloadContent") or []}
            cal = payloads.get("com.apple.caldav.account", {})
            mail = payloads.get("com.apple.mail.managed", {})
            (room.ok if cal.get("CalDAVHostName") == WEBMAIL else room.fail)(
                f"mobileconfig CalDAV host is {WEBMAIL} (got {cal.get('CalDAVHostName')})"
            )
            (room.ok if mail.get("IncomingMailServerHostName") == MAILHOST else room.fail)(
                f"mobileconfig IMAP host is {MAILHOST} (got {mail.get('IncomingMailServerHostName')})"
            )
            (room.ok if mail.get("EmailAddress") == USER else room.fail)(
                f"mobileconfig identity is {USER}"
            )
            pw_keys = [
                (k, v) for p in mc.get("PayloadContent") or []
                for k, v in p.items() if "password" in k.lower()
            ]
            bad = [(k, v) for k, v in pw_keys if isinstance(v, str) and v]
            (room.ok if not bad else room.fail)(
                "mobileconfig carries NO password material "
                f"(username-only profile; offender: {bad[:1]})" if not bad else
                f"mobileconfig leaks password material: {bad[:2]}"
            )
        else:
            room.fail("mobileconfig contract skipped (unparseable)")
        homeserver = (element.get("default_server_config") or {}).get("m.homeserver") or {}
        (room.ok if homeserver.get("base_url") == f"https://{CHAT}/" else room.fail)(
            f"element base_url pins https://{CHAT}/ (got {homeserver.get('base_url')})"
        )

        # davx5 card: exact SOGo DAV endpoint + identity, password placeholder only
        (room.ok if f"https://{WEBMAIL}/SOGo/dav/{USER}/" in dx_text else room.fail)(
            f"davx5 card carries the SOGo DAV endpoint "
            f"https://{WEBMAIL}/SOGo/dav/{USER}/"
        )
        (room.ok if dx_text.count(USER) >= 2 else room.fail)(
            "davx5 card names the profile identity in endpoint + username"
        )
        pw_lines = re.findall(r"Passwort:[^\S\n]*(\S+)", dx_text)
        (room.ok if pw_lines and all(ln.startswith("<") for ln in pw_lines) else room.fail)(
            "davx5 card keeps the password a placeholder — no secret is printed "
            f"(offender: {pw_lines[:1]})"
        )

        # ── 3. the sheet: one QR per profile, decoded from the pixels ────
        sheet = sheet_path.read_text(encoding="utf-8") if sheet_path.exists() else ""
        attrs = sheet_qr_payloads(sheet)
        for cid, expect in EXPECT_QR.items():
            if cid not in attrs:
                room.fail(f"sheet card '{cid}' embeds no QR (data-qr-payload missing)")
                continue
            payload = attrs[cid]
            try:
                matrix, size = sheet_qr_matrix(sheet, cid)
                decoded = decode_qr(matrix).decode()
            except ValueError as e:
                room.fail(f"card '{cid}': QR does not decode: {e}")
                continue
            (room.ok if (size - 17) % 4 == 0 and 21 <= size <= 57 else room.fail)(
                f"card '{cid}' QR is a plausible module grid ({size}x{size})"
            )
            (room.ok if decoded == expect else room.fail)(
                f"card '{cid}' QR decodes to the download URL {expect} "
                f"(decoded {decoded!r})"
            )
            (room.ok if decoded == payload else room.fail)(
                f"card '{cid}' QR pixels match its data-qr-payload attribute"
            )

        # ── 4. sheet references the P1-3 profile doc + per-platform cards ─
        (room.ok if "docs/config-profiles.md" in sheet else room.fail)(
            "rollout sheet references docs/config-profiles.md (P1-3 profile set)"
        )
        for cid, label in (("mobileconfig", "iOS profile card"),
                           ("davx5", "Android/DAVx5 card"),
                           ("element", "Element mobile card")):
            chunk = sheet.split(f'<section class="card" id="{cid}"', 1)
            if len(chunk) < 2:
                room.fail(f"{label} ('{cid}') present in the sheet")
                continue
            body = chunk[1].split("</section>", 1)[0]
            has_steps = "<ol>" in body
            has_link = f'href="{EXPECT_QR[cid]}"' in body
            (room.ok if has_steps and has_link else room.fail)(
                f"{label} has 1-tap steps + direct download link"
            )

        # ── 5. no secret leaks into a QR payload ─────────────────────────
        leak = []
        for cid, expect in EXPECT_QR.items():
            for payload in (attrs.get(cid, ""),):
                if payload != expect:
                    continue
                if not payload.startswith("https://"):
                    leak.append((cid, "not https"))
                if "@" in payload:
                    leak.append((cid, "userinfo in URL"))
                if "?" in payload or "#" in payload:
                    leak.append((cid, "query/fragment in URL"))
                if any(m in payload.lower() for m in SECRET_MARKERS):
                    leak.append((cid, "credential marker in URL"))
        (room.ok if not leak else room.fail)(
            "QR payloads are bare tenant-web https URLs — no secrets "
            f"(offender: {leak[:1]})" if not leak else
            f"QR payload leaks secret-ish material: {leak[:2]}"
        )

    return 0 if room.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
