#!/usr/bin/env python3
"""
tests/00-static/check_einvoice_xml_parser.py — Layer 0 guard for the
e-invoice XML ingestion contract.

Discovered live (2026-12-23, openedusuite.org): paperless-ngx 3.6 dropped
raw XML ingestion entirely — the parser registry has no text/xml handler,
so the watchfiles consumer silently skips every XML drop in /consume and
post_document answers "File type text/xml not supported". The intake
contract (docs/paperless-intake.md) archives UBL/CII XML verbatim with the
gobd-10y retention tag, so the suite ships its own parser plugin in the
paperless-oidc image (images/paperless-oidc/einvoice-xml-parser/,
registered via the paperless_ngx.parsers entrypoint group).

This check pins that contract end to end:

  1. image-plugin   einvoice-xml-parser ships a parser class declaring
                    text/xml + application/xml and the required registry
                    class attributes.
  2. dockerfile     the paperless-oidc Dockerfile installs the plugin and
                    asserts the entrypoint at build time.
  3. entrypoint     pyproject wires the class into paperless_ngx.parsers.
  4. semantics      xml_to_text() indexes element paths + values and falls
                    back to raw bytes for non-well-formed input (never
                    silently loses content).
  5. polling        services/paperless.yml sets PAPERLESS_CONSUMER_POLLING
                    _INTERVAL (the 3.x name) — the old PAPERLESS_CONSUMER_
                    POLLING is silently ignored and the consumer falls back
                    to inotify, which never fires across the bind mount on
                    Virtuozzo kernels.
  6. docs           docs/paperless-intake.md documents the XML ingestion
                    path and the polling knob.

Runs on any fresh checkout (stdlib + PIL NOT required — the parser module
is imported with django/PIL stubbed).

Usage: python3 tests/00-static/check_einvoice_xml_parser.py
"""
import importlib.util
import re
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT  # noqa: E402

PLUGIN = ROOT / "images/paperless-oidc/einvoice-xml-parser"
DOCKERFILE = ROOT / "images/paperless-oidc/Dockerfile"
PAPERLESS_YML = ROOT / "services/paperless.yml"
INTAKE_DOC = ROOT / "docs/paperless-intake.md"


def load_parser_module():
    """Import the parser module with django/PIL stubbed out."""
    pkg_dir = PLUGIN / "opensme_einvoice_xml"
    for name in (
        "django.conf",
        "PIL",
        "PIL.Image",
        "PIL.ImageDraw",
        "PIL.ImageFont",
    ):
        sys.modules.setdefault(name, types.ModuleType(name))
    sys.modules["django.conf"].settings = object()
    spec = importlib.util.spec_from_file_location(
        "opensme_einvoice_xml", pkg_dir / "__init__.py",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main():
    result = Result("check-einvoice-xml-parser")
    result.header("Layer 0: e-invoice XML ingestion contract")

    failures: list[str] = []

    # ── 1. The parser plugin exists and declares the contract ─────────
    result.info("Check 1: parser plugin declares text/xml + registry attrs")
    if not (PLUGIN / "opensme_einvoice_xml/__init__.py").is_file():
        failures.append(
            "images/paperless-oidc/einvoice-xml-parser/opensme_einvoice_xml/"
            "__init__.py is missing"
        )
    else:
        m = load_parser_module()
        mimes = m._SUPPORTED_MIME_TYPES
        if "text/xml" not in mimes or "application/xml" not in mimes:
            failures.append(
                f"parser mime map lacks text/xml|application/xml: {mimes}"
            )
        for attr in ("name", "version", "author", "url"):
            if not getattr(m.UBLXmlDocumentParser, attr, None):
                failures.append(
                    f"UBLXmlDocumentParser lacks registry attribute '{attr}'"
                )
        if m.UBLXmlDocumentParser.supported_mime_types() != dict(mimes):
            failures.append("supported_mime_types() does not mirror the map")
        if m.UBLXmlDocumentParser.score("text/xml", "x.xml") != 10:
            failures.append("score() must return 10 for text/xml")
        if m.UBLXmlDocumentParser.score("application/pdf", "x.pdf") is not None:
            failures.append("score() must return None for unsupported mimes")

    # ── 2. Semantics: searchable text, raw fallback ───────────────────
    result.info("Check 2: xml_to_text indexes elements, falls back raw")
    ubl = (
        b'<?xml version="1.0"?>'
        b'<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:'
        b'Invoice-2" xmlns:cbc="urn:oasis:names:specification:ubl:schema:'
        b'xsd:CommonBasicComponents-2">'
        b"<cbc:ID>INV-SMOKE-MARKER-1</cbc:ID>"
        b"<cbc:PayableAmount currencyID=\"EUR\">1190.00</cbc:PayableAmount>"
        b"</Invoice>"
    )
    text = m.xml_to_text(ubl)
    if "INV-SMOKE-MARKER-1" not in text or "1190.00" not in text:
        failures.append("xml_to_text lost element values (marker/amount)")
    if "/@currencyID" not in text:
        failures.append("xml_to_text drops attributes (currencyID)")
    fallback = m.xml_to_text(b"<not-closed")
    if "<not-closed" not in fallback:
        failures.append("xml_to_text must fall back to raw bytes on ParseError")

    # ── 3. Dockerfile installs + asserts the entrypoint ──────────────
    result.info("Check 3: Dockerfile installs the parser plugin")
    df = DOCKERFILE.read_text()
    if "einvoice-xml-parser" not in df:
        failures.append("Dockerfile does not COPY/install einvoice-xml-parser")
    if "paperless_ngx.parsers" not in df:
        failures.append(
            "Dockerfile does not assert the paperless_ngx.parsers entrypoint"
        )

    # ── 4. pyproject wires the entrypoint group ──────────────────────
    result.info("Check 4: pyproject entry point group")
    pyproject = (PLUGIN / "pyproject.toml").read_text()
    if 'paperless_ngx.parsers' not in pyproject:
        failures.append(
            "pyproject.toml does not register under paperless_ngx.parsers"
        )
    if "opensme_einvoice_xml:UBLXmlDocumentParser" not in pyproject:
        failures.append("pyproject.toml entry point does not name the class")

    # ── 5. Polling knob uses the 3.x env name ────────────────────────
    result.info("Check 5: paperless.yml polling env (3.x rename)")
    yml = PAPERLESS_YML.read_text()
    if "PAPERLESS_CONSUMER_POLLING_INTERVAL" not in yml:
        failures.append(
            "services/paperless.yml lacks PAPERLESS_CONSUMER_POLLING_INTERVAL "
            "(3.x name; PAPERLESS_CONSUMER_POLLING is silently ignored)"
        )
    if re.search(r"^\s*PAPERLESS_CONSUMER_POLLING:", yml, re.M):
        failures.append(
            "services/paperless.yml still sets the dead "
            "PAPERLESS_CONSUMER_POLLING env"
        )

    # ── 6. Docs mention the XML path + polling knob ──────────────────
    result.info("Check 6: intake docs mention XML ingestion + polling")
    doc = INTAKE_DOC.read_text()
    if "PAPERLESS_CONSUMER_POLLING_INTERVAL" not in doc:
        failures.append(
            "docs/paperless-intake.md does not document the polling env"
        )
    if "3.6" not in doc or "xml" not in doc.lower():
        failures.append(
            "docs/paperless-intake.md does not describe the 3.6 XML contract"
        )

    if failures:
        result.fail("e-invoice XML ingestion contract broken")
        for f in failures:
            print(f"  ✗ {f}")
    else:
        result.ok(
            "e-invoice XML contract pinned: parser plugin (text/xml + "
            "application/xml) ships in paperless-oidc with entrypoint "
            "assertion, xml_to_text indexes elements w/ raw fallback, "
            "paperless.yml uses PAPERLESS_CONSUMER_POLLING_INTERVAL, docs "
            "document both"
        )
    return 0 if result.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
