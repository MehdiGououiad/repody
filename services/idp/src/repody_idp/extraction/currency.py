"""Does the currency the model returned contradict the one printed beside the amounts?

Only a sign that names its currency counts: an ISO 4217 code, ``€``, ``N$``. A bare ``$`` or ``R``
fits several, and OCR misses others (``₹``, Arabic script), so finding none says nothing.
"""

import re
from collections.abc import Iterable

from babel.numbers import is_currency

# The signs OCR can read, and every currency written with them.
_SIGNS = {
    "€": {"EUR"},
    "US$": {"USD"},
    "N$": {"NAD"},
    "NZ$": {"NZD"},
    "A$": {"AUD"},
    "AU$": {"AUD"},
    "C$": {"CAD", "NIO"},
    "CA$": {"CAD"},
    "HK$": {"HKD"},
    "NT$": {"TWD"},
    "R$": {"BRL"},
    "S$": {"SGD"},
    "DH": {"MAD", "AED"},
    "DHS": {"MAD", "AED"},
}
_SIGN = re.compile(r"€|(?<![A-Za-z])[A-Z]{1,2}\$|(?<![A-Za-z])DHS?(?![A-Za-z])", re.IGNORECASE)
# ``ALL`` and ``TOP`` are currencies too: a code counts only right beside an amount with decimals.
_CODE = re.compile(
    r"(?<=[.,]\d\d)\s?([A-Z]{3})(?![A-Za-z])"
    r"|(?<![A-Za-z])([A-Z]{3})\s?-?(?=\d[\d ,.']*[.,]\d\d(?!\d))"
)


def contradicted(value: str, printed: Iterable[str]) -> bool:
    """``value`` is no currency, or every currency the page names is another one."""
    code = value.strip().upper()
    if not is_currency(code):
        return True
    named: set[str] = set()
    for text in printed:
        if re.search(rf"(?<![A-Za-z]){code}(?![A-Za-z])", text):
            return False
        for sign in _SIGN.findall(text):
            named |= _SIGNS.get(sign.upper(), set())
        for match in _CODE.finditer(text):
            found = match[1] or match[2]
            if is_currency(found):
                named.add(found)
    return bool(named) and code not in named
