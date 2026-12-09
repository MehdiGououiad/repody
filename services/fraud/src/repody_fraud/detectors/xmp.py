"""Untrusted XMP packets, parsed with the standard library.

Python's XML parsers are safe against entity-expansion ("billion laughs", quadratic blowup) and
large-token attacks from Expat 2.7.2, and Expat never opens files or network connections
(https://docs.python.org/3.14/library/xml.html#xml-security). A worker built against an older
Expat refuses to start rather than parse attacker-controlled metadata.
"""

import pyexpat
from xml.etree import ElementTree

MIN_EXPAT = (2, 7, 2)

if pyexpat.version_info < MIN_EXPAT:
    raise RuntimeError(
        f"{pyexpat.EXPAT_VERSION} is older than Expat {'.'.join(map(str, MIN_EXPAT))}: "
        "untrusted XMP cannot be parsed safely"
    )


def parse_xmp(packet: bytes) -> ElementTree.Element | None:
    """The packet's root element, or None when it is not well-formed XML."""
    try:
        return ElementTree.fromstring(packet)  # noqa: S314 - Expat >= 2.7.2, checked above
    except (ElementTree.ParseError, ValueError):
        return None
