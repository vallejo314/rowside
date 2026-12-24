"""SpreadsheetML `_xHHHH_` escape decoder for `.xlsx` cell strings.

`decode_spreadsheet_text`, `escaped_text_value`, and
`read_escaped_shared_strings` recover original shared, inline, and cached
formula strings from raw XML so `openpyxl`'s default unescaping does not
corrupt protected `_x005F_` markers or UTF-16 surrogate pairs.
"""

import re
from xml.etree.ElementTree import Element
from zipfile import ZipFile

from defusedxml.ElementTree import iterparse

_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_ESCAPE = re.compile(r"_x([0-9A-Fa-f]{4})_")
_UTF16_SURROGATE_START = 0xD800
_UTF16_SURROGATE_END = 0xDFFF


def decode_spreadsheet_text(value: str) -> str:
    """Decode original escapes once and preserve protected literal markers.

    Escaped underscores protect the next marker from decoding. UTF-16
    surrogate pairs are combined into their Unicode character.
    """
    if "_x" not in value:
        return value
    decoded = _ESCAPE.sub(lambda match: chr(int(match.group(1), 16)), value)
    if any(_UTF16_SURROGATE_START <= ord(character) <= _UTF16_SURROGATE_END for character in decoded):
        return decoded.encode("utf-16-le", errors="surrogatepass").decode("utf-16-le")
    return decoded


def escaped_text_value(node: Element) -> str | None:
    """Decode escaped text from a `<si>` or `<is>` XML element, or return `None`.

    Decodes `<t>` and rich-text `<r>/<t>` runs separately and ignores phonetic
    guides. Returns `None` when the text contains no escape markers so callers
    can keep `openpyxl`'s value without storing an override.
    """
    pieces: list[str] = []
    for child in node:
        if child.tag == f"{{{_NS}}}t":
            pieces.append(child.text or "")
        elif child.tag == f"{{{_NS}}}r":
            pieces.append(child.findtext(f"{{{_NS}}}t", ""))
    original = "".join(pieces)
    if _ESCAPE.search(original) is None and "x005F_" not in original:
        return None
    return "".join(decode_spreadsheet_text(piece) for piece in pieces)


def read_escaped_shared_strings(archive: ZipFile, path: str | None) -> dict[int, str]:
    """Stream `sharedStrings.xml` and return `{index: text}` overrides for escaped entries.

    Returns an empty dict when `path` is `None`, and omits entries without
    SpreadsheetML escape markers.
    """
    if path is None:
        return {}
    corrected: dict[int, str] = {}
    index = 0
    with archive.open(path) as stream:
        for _event, node in iterparse(stream, events=("end",)):
            if node.tag == f"{{{_NS}}}si":
                value = escaped_text_value(node)
                if value is not None:
                    corrected[index] = value
                index += 1
                node.clear()
    return corrected
