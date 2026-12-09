import pyexpat

from repody_fraud.detectors.xmp import MIN_EXPAT, parse_xmp


def test_runs_on_an_expat_safe_for_untrusted_xml():
    assert pyexpat.version_info >= MIN_EXPAT


def test_parses_a_packet_and_refuses_malformed_xml():
    root = parse_xmp(b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><a b="1"/></x:xmpmeta>')
    assert root is not None
    assert parse_xmp(b"<unclosed") is None


def test_entity_expansion_is_refused():
    lol = b"".join(
        [
            b'<?xml version="1.0"?><!DOCTYPE l [<!ENTITY a "aaaaaaaaaa">',
            *(
                f'<!ENTITY {chr(98 + i)} "{("&" + chr(97 + i) + ";") * 10}">'.encode()
                for i in range(9)
            ),
            b"]><l>&j;</l>",
        ]
    )
    assert parse_xmp(lol) is None
