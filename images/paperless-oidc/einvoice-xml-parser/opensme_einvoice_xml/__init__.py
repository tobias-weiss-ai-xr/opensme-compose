# opensme e-invoice XML parser for Paperless-ngx 3.6.x
#
# WHY THIS EXISTS (2026-12-23): paperless-ngx 3.6 dropped raw XML ingestion —
# the new watchfiles consumer + post_document API both reject text/xml
# ("File type text/xml not supported", registry get_parser_for_file → None),
# so scripts/paperless-intake.sh's UBL/CII drops never got consumed (the
# intake contract in docs/paperless-intake.md archives the e-invoice XML
# verbatim with the gobd-10y retention tag). This plugin registers a parser
# for text/xml + application/xml via the paperless_ngx.parsers entrypoint
# group: the XML is stored verbatim as the original, indexed as searchable
# text (element paths + values, so invoice numbers/markers/IBANs are
# findable), and thumbed like the plain-text parser.
#
# The registry requires CLASS-LEVEL attributes: name, version, author, url,
# supported_mime_types (classmethod), score (classmethod).

from __future__ import annotations

import logging
import shutil
import tempfile
import xml.etree.ElementTree as ET  # noqa: N817 (stdlib convention)
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Self

from django.conf import settings
from PIL import Image
from PIL import ImageDraw
from PIL import ImageFont

if TYPE_CHECKING:
    import datetime

logger = logging.getLogger("opensme.einvoice_xml")

_SUPPORTED_MIME_TYPES: dict[str, str] = {
    "text/xml": ".xml",
    "application/xml": ".xml",
}

_MAX_XML_BYTES = 8 * 1024 * 1024  # mirrors paperless-intake.sh classify bound


def _local(tag: str) -> str:
    """Strip an optional XML namespace from a tag name."""
    return tag.rsplit("}", 1)[-1]


def xml_to_text(payload: bytes) -> str:
    """Render an XML document as searchable, human-readable text.

    Emits one `path: value` line per element with text content (paths are
    local names joined with '/', namespaced-free), so UBL ids, amounts,
    party names and any embedded marker text are all indexed. Falls back to
    the raw bytes for non-well-formed documents so the content is still
    searchable and never silently lost.
    """
    try:
        root = ET.fromstring(payload)
    except ET.ParseError:
        return payload.decode("utf-8", errors="replace")

    lines: list[str] = []

    def walk(elem: ET.Element, prefix: str) -> None:
        path = f"{prefix}/{_local(elem.tag)}" if prefix else _local(elem.tag)
        text = (elem.text or "").strip()
        if text:
            lines.append(f"{path}: {text}")
        for attr_name, attr_val in elem.attrib.items():
            lines.append(f"{path}/@{_local(attr_name)}: {attr_val}")
        for child in elem:
            walk(child, path)

    walk(root, "")
    lines.append(f"root: {_local(root.tag)}")
    return "\n".join(lines)


class UBLXmlDocumentParser:
    """Parse e-invoice XML (XRechnung UBL, ZUGFeRD/Factur-X CII) for Paperless.

    The original XML is kept verbatim; the searchable text is a flattened
    element dump produced by xml_to_text().
    """

    name: str = "openSME E-Invoice XML Parser"
    version: str = "1.0.0"
    author: str = "openSME suite"
    url: str = "https://github.com/tobias-weiss-ai-xr/opensme-compose"

    @classmethod
    def supported_mime_types(cls) -> dict[str, str]:
        return dict(_SUPPORTED_MIME_TYPES)

    @classmethod
    def score(
        cls,
        mime_type: str,
        filename: str,
        path: Path | None = None,
    ) -> int | None:
        if mime_type in _SUPPORTED_MIME_TYPES:
            return 10
        return None

    @property
    def can_produce_archive(self) -> bool:
        return False

    @property
    def requires_pdf_rendition(self) -> bool:
        return False

    def __init__(self, logging_group: object = None) -> None:
        settings.SCRATCH_DIR.mkdir(parents=True, exist_ok=True)
        self._tempdir = Path(
            tempfile.mkdtemp(prefix="paperless-xml-", dir=settings.SCRATCH_DIR),
        )
        self._text: str | None = None

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        logger.debug("Cleaning up temporary directory %s", self._tempdir)
        shutil.rmtree(self._tempdir, ignore_errors=True)

    def configure(self, context: object) -> None:
        pass

    def parse(
        self,
        document_path: Path,
        mime_type: str,
        *,
        produce_archive: bool = True,
    ) -> None:
        payload = Path(document_path).read_bytes()
        if len(payload) > _MAX_XML_BYTES:
            # Keep the archive-complete guarantee: oversize XML still gets
            # indexed (truncated) rather than rejected wholesale.
            logger.warning(
                "XML document %s exceeds %d bytes; indexing truncated",
                document_path.name,
                _MAX_XML_BYTES,
            )
            payload = payload[:_MAX_XML_BYTES]
        self._text = xml_to_text(payload)

    def get_text(self) -> str:
        return self._text or ""

    def get_date(self) -> datetime.datetime | None:
        return None

    def get_page_count(self, mime_type: str, document_path: Path) -> int:
        """XML documents have no pages; the thumbnail is single-page."""
        return 1

    def get_archive_path(self) -> Path | None:
        return None

    def get_thumbnail(self, document_path: Path, mime_type: str) -> Path:
        text = self.get_text()[:100_000] or "[empty XML document]"
        img = Image.new("RGB", (500, 700), color="white")
        draw = ImageDraw.Draw(img)
        font = ImageFont.truetype(
            font=settings.THUMBNAIL_FONT_NAME,
            size=16,
            layout_engine=ImageFont.Layout.BASIC,
        )
        draw.multiline_text((5, 5), text, font=font, fill="black", spacing=4)
        thumb = self._tempdir / "thumbnail.webp"
        img.save(thumb, format="WEBP")
        return thumb

    def get_metadata(self) -> list[dict[str, str]]:
        return []
