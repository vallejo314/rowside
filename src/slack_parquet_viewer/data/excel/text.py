"""Restore escaped text from the original SpreadsheetML parts."""

import re
from xml.etree.ElementTree import Element
from zipfile import ZipFile

from defusedxml.ElementTree import iterparse

_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_ESCAPE = re.compile(r"_x([0-9A-Fa-f]{4})_")


def decode_spreadsheet_text(value: str) -> str:
    """Decode original escapes once and preserve protected literal markers.

    Escaped underscores protect the next marker from decoding. UTF-16
    surrogate pairs are combined into their Unicode character.
    """
    if "_x" not in value:
        return value
    decoded = _ESCAPE.sub(lambda match: chr(int(match.group(1), 16)), value)
    if any(0xD800 <= ord(character) <= 0xDFFF for character in decoded):
        return decoded.encode("utf-16-le", errors="surrogatepass").decode("utf-16-le")
    return decoded


def escaped_text_value(node: Element) -> str | None:
    """Restore escaped text, decoding rich-text runs separately.

    Phonetic guides are excluded because they do not contribute to cell text.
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
    """Read escaped shared strings from the validated ZIP package.

    These original values override the workbook reader's decoded values.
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
