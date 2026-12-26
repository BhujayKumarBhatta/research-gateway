"""Validate article XML before returning any text to the caller."""

from __future__ import annotations

import re
from xml.etree import ElementTree as ET

from research_gateway.sources.base import ProviderPayloadError

MAX_ARTICLE_BYTES = 8 * 1024 * 1024


def _tag(element: ET.Element) -> str:
    return element.tag.rsplit("}", 1)[-1].lower().replace("-", "").replace("_", "")


def parse_body(xml: bytes, article_number: str, doi: str | None) -> str:
    """Extract readable text, including inline markup, headings and table cells."""
    try:
        data = xml.decode("utf-8-sig")
        # No custom entity expansion, external document retrieval or HTML login pages.
        if "\x00" in data or re.search(r"<!ENTITY|<!DOCTYPE\s+html", data, re.I):
            raise ValueError
        root = ET.fromstring(data)
    except (ET.ParseError, ValueError, LookupError):
        raise ProviderPayloadError("Invalid IEEE article XML.") from None

    if _tag(root) in {"html", "error", "errors", "fault"}:
        raise ProviderPayloadError("IEEE did not return an article.")
    bodies = []
    for node in root.iter():
        tag = _tag(node)
        if tag in {"body", "articlebody", "fulltext"}:
            bodies.append(node)
        if tag == "articlenumber" and (node.text or "").strip() != article_number:
            raise ProviderPayloadError("IEEE article identifier mismatch.")
        if (
            tag == "articleid"
            and node.get("pub-id-type") == "doi"
            and doi
            and (node.text or "").strip().casefold() != doi.casefold()
        ):
            raise ProviderPayloadError("IEEE DOI mismatch.")

    # Prefer a structured body inside a full-text wrapper.
    structured = [item for item in bodies if _tag(item) != "fulltext"]
    candidates = structured or bodies
    if len(candidates) != 1:
        raise ProviderPayloadError("Expected one IEEE article body.")
    body = candidates[0]
    if (
        _tag(body) == "fulltext"
        and len(body)
        and not any(_tag(item) in {"sec", "section", "p", "para"} for item in body.iter())
    ):
        raise ProviderPayloadError("Unrecognized IEEE full text structure.")
    blocks = {"sec", "section", "title", "p", "para", "caption", "tr", "listitem", "heading"}
    for item in body.iter():
        tag = _tag(item)
        if tag in {"abstract", "error", "fault", "html", "form"}:
            raise ProviderPayloadError("IEEE returned a non-article payload.")
        if tag in blocks:
            item.text = "\n" + (item.text or "")
            item.tail = "\n" + (item.tail or "")
        elif tag in {"td", "th"}:
            item.tail = " | " + (item.tail or "")
    lines = (" ".join(line.split()) for line in "".join(body.itertext()).splitlines())
    text = "\n".join(line for line in lines if line)
    if not text or text.lower().startswith(
        (
            "sign in",
            "access denied",
            "access restricted",
            "<html",
            "unauthorized",
            "not authorized",
            "invalid api key",
            "authentication required",
            "not entitled",
            "full text is unavailable",
            "full text is not available",
            "permission denied",
            "you do not have access",
        )
    ):
        raise ProviderPayloadError("No readable IEEE article body.")
    return text
