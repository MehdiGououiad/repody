"""Tier-2 deterministic identity, IBAN/BIC, phone, ICAO 9303 MRZ, and tax ID validators."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import phonenumbers
import pycountry
from schwifty import BIC, IBAN

from repody_common.contracts import FraudFinding
from repody_fraud.detectors.semantic.financial import first_field, parse_date
from repody_fraud.schemas.policy import FraudPolicy, locale_to_country_code

_MRZ_WEIGHTS = (7, 3, 1)

# ICAO 9303 nationality codes that differ from ISO 3166 alpha-3 (Doc 9303 Part 3, section 5).
_ICAO_EXTRA_CODES: dict[str, frozenset[str]] = {
    "DE": frozenset({"D"}),
    "GB": frozenset({"GBD", "GBN", "GBO", "GBP", "GBS"}),
}
_ISO2_ALIASES = {"UK": "GB"}

_FR_TVA_ALPHA = "0123456789ABCDEFGHJKLMNPQRSTUVWXYZ"
_ES_NIF_LETTERS = "TRWAGMYFPDXBNJZSQVHLCKE"
_ES_CIF_LETTERS = "JABCDEFGHI"
_SUPPORTED_EU_VAT_PREFIXES = frozenset({"FR", "DE", "ES", "IT", "BE", "NL", "LU", "PT"})


@dataclass(frozen=True, slots=True)
class _MrzGeometry:
    mrz_format: str
    doc_number: str
    birth_yymmdd: str
    expiry_yymmdd: str
    nationality: str
    sex: str
    surname: str
    given_names: str
    name_field_len: int
    checks: list[tuple[str, str, str]]


def _mrz_char_value(ch: str) -> int:
    if ch == "<":
        return 0
    if "0" <= ch <= "9":
        return ord(ch) - ord("0")
    if "A" <= ch <= "Z":
        return ord(ch) - ord("A") + 10
    return 0


def compute_mrz_check_digit(value: str) -> str:
    """Compute an ICAO Doc 9303 Part 3 check digit using ``7, 3, 1`` weights mod 10."""
    total = sum(_mrz_char_value(ch) * _MRZ_WEIGHTS[i % 3] for i, ch in enumerate(value.upper()))
    return str(total % 10)


def _clean_alnum(value: str) -> str:
    return re.sub(r"[\s\-./]", "", value.strip().upper())


def _luhn_valid(digits: str) -> bool:
    if not digits.isdigit():
        return False
    total = 0
    for idx, ch in enumerate(reversed(digits)):
        d = int(ch)
        if idx % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def _iso7064_mod97_10_valid(alnum: str) -> bool:
    """Verify ISO 7064 Mod 97-10 (``A=10..Z=35``, remainder == 1)."""
    if not alnum.isalnum():
        return False
    expanded = "".join(str(ord(ch) - 55) if "A" <= ch <= "Z" else ch for ch in alnum)
    rem = 0
    for ch in expanded:
        rem = (rem * 10 + int(ch)) % 97
    return rem == 1


def validate_fr_siren(value: str) -> bool:
    """Validate French SIREN (9-digit Luhn checksum)."""
    cleaned = _clean_alnum(value)
    if len(cleaned) != 9 or not cleaned.isdigit() or cleaned == "000000000":
        return False
    return _luhn_valid(cleaned)


def validate_fr_siret(value: str) -> bool:
    """Validate French SIRET (14-digit Luhn checksum with valid 9-digit SIREN prefix)."""
    cleaned = _clean_alnum(value)
    if len(cleaned) != 14 or not cleaned.isdigit():
        return False
    if not validate_fr_siren(cleaned[:9]):
        return False
    if _luhn_valid(cleaned):
        return True
    # Official INSEE exception for La Poste (SIREN 356000000): sum of digits mod 5 == 0.
    return cleaned.startswith("356000000") and sum(int(d) for d in cleaned) % 5 == 0


def validate_fr_tva(value: str) -> bool:
    """Validate French TVA intracommunautaire (``FR`` + Mod-97 key + valid SIREN)."""
    cleaned = _clean_alnum(value)
    if len(cleaned) != 13 or not cleaned.startswith("FR"):
        return False
    key = cleaned[2:4]
    siren = cleaned[4:]
    if not validate_fr_siren(siren):
        return False
    if key.isdigit():
        expected = (12 + 3 * (int(siren) % 97)) % 97
        return int(key) == expected
    # Official DGFiP alphanumeric key (excluding O and I)
    if key[0] not in _FR_TVA_ALPHA or key[1] not in _FR_TVA_ALPHA:
        return False
    if key[0].isdigit():
        s = _FR_TVA_ALPHA.index(key[0]) * 24 + _FR_TVA_ALPHA.index(key[1]) - 10
    else:
        s = _FR_TVA_ALPHA.index(key[0]) * 34 + _FR_TVA_ALPHA.index(key[1]) - 100
    if s < 0:
        return False
    return (int(siren) + 1 + s // 11) % 11 == s % 11


def validate_fr_nir(value: str) -> bool:
    """Validate French NIR / INSEE social security number (15 chars, Mod-97-97 key)."""
    cleaned = _clean_alnum(value)
    if len(cleaned) != 15:
        return False
    body = cleaned[:13]
    key_str = cleaned[13:]
    if not key_str.isdigit():
        return False
    key = int(key_str)
    if not (1 <= key <= 97):
        return False

    if body[0] not in {"1", "2", "3", "4", "7", "8"}:
        return False
    if not (body[1:5].isdigit() and body[7:13].isdigit()):
        return False

    month = int(body[3:5])
    if month == 0 or (13 <= month <= 19):
        return False

    dept = body[5:7]
    if dept == "2A":
        num_body = int(body[:5] + "19" + body[7:])
    elif dept == "2B":
        num_body = int(body[:5] + "18" + body[7:])
    elif dept.isdigit():
        num_body = int(body)
    else:
        return False

    return key == 97 - (num_body % 97)


def _validate_de_vat(digits: str) -> bool:
    if len(digits) != 9 or not digits.isdigit() or digits[0] == "0":
        return False
    product = 10
    for ch in digits[:8]:
        s = (int(ch) + product) % 10
        if s == 0:
            s = 10
        product = (2 * s) % 11
    check = (11 - product) % 10
    return check == int(digits[8])


def _validate_be_vat(digits: str) -> bool:
    if len(digits) != 10 or not digits.isdigit() or digits[0] not in ("0", "1"):
        return False
    return 97 - (int(digits[:8]) % 97) == int(digits[8:10])


def _validate_lu_vat(digits: str) -> bool:
    if len(digits) != 8 or not digits.isdigit():
        return False
    return int(digits[:6]) % 89 == int(digits[6:8])


def _validate_pt_vat(digits: str) -> bool:
    if len(digits) != 9 or not digits.isdigit() or digits[0] == "0":
        return False
    weights = (9, 8, 7, 6, 5, 4, 3, 2)
    total = sum(int(d) * w for d, w in zip(digits[:8], weights, strict=True))
    rem = total % 11
    check = 0 if rem < 2 else 11 - rem
    return check == int(digits[8])


def _validate_it_vat(digits: str) -> bool:
    if len(digits) != 11 or not digits.isdigit() or int(digits[:7]) == 0:
        return False
    office = int(digits[7:10])
    if not (1 <= office <= 100 or office in (120, 121, 888, 999)):
        return False
    total = 0
    for idx, ch in enumerate(digits[:10]):
        d = int(ch)
        if idx % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    check = (10 - (total % 10)) % 10
    return check == int(digits[10])


def _validate_nl_vat(body: str) -> bool:
    if len(body) != 12 or body[9] != "B":
        return False
    num_part = body[:9]
    suffix = body[10:12]
    if not (num_part.isdigit() and suffix.isdigit()) or suffix == "00":
        return False
    # Classic 11-proef (companies)
    weights = (9, 8, 7, 6, 5, 4, 3, 2)
    rem = sum(int(d) * w for d, w in zip(num_part[:8], weights, strict=True)) % 11
    if rem < 10 and rem == int(num_part[8]):
        return True
    # Post-2020 Mod-97-10 format (sole proprietors)
    return _iso7064_mod97_10_valid("NL" + body)


def _validate_es_vat(body: str) -> bool:
    if len(body) != 9:
        return False
    first, middle, last = body[0], body[1:8], body[8]
    # Spanish NIF (8 digits + letter)
    if body[:8].isdigit() and last.isalpha():
        return last == _ES_NIF_LETTERS[int(body[:8]) % 23]
    # Spanish NIE (X/Y/Z + 7 digits + letter)
    if first in ("X", "Y", "Z") and middle.isdigit() and last.isalpha():
        prefix_digit = {"X": "0", "Y": "1", "Z": "2"}[first]
        return last == _ES_NIF_LETTERS[int(prefix_digit + middle) % 23]
    # Spanish CIF ([A-HJNP-SUVW] + 7 digits + control digit/letter)
    if first in "ABCDEFGHJNPQRSUVW" and middle.isdigit():
        even_sum = sum(int(middle[i]) for i in (1, 3, 5))
        odd_sum = 0
        for i in (0, 2, 4, 6):
            doubled = int(middle[i]) * 2
            odd_sum += (doubled // 10) + (doubled % 10)
        unit = (10 - ((even_sum + odd_sum) % 10)) % 10
        expected_digit = str(unit)
        expected_letter = _ES_CIF_LETTERS[unit]
        if first in "ABEH":
            return last == expected_digit
        if first in "KPQRSNW":
            return last == expected_letter
        return last in (expected_digit, expected_letter)
    return False


def validate_eu_vat(value: str) -> bool:
    """Validate EU VAT numbers (FR, DE, ES, IT, BE, NL, LU, PT) with structural + checksum rules."""
    cleaned = _clean_alnum(value)
    if len(cleaned) < 4:
        return False
    prefix, body = cleaned[:2], cleaned[2:]
    if prefix == "FR":
        return validate_fr_tva(cleaned)
    if prefix == "DE":
        return _validate_de_vat(body)
    if prefix == "BE":
        return _validate_be_vat(body)
    if prefix == "LU":
        return _validate_lu_vat(body)
    if prefix == "PT":
        return _validate_pt_vat(body)
    if prefix == "IT":
        return _validate_it_vat(body)
    if prefix == "NL":
        return _validate_nl_vat(body)
    if prefix == "ES":
        return _validate_es_vat(body)
    return False


def validate_lei(value: str) -> bool:
    """Validate ISO 17442 Legal Entity Identifier (20-char alphanumeric, ISO 7064 Mod 97-10)."""
    cleaned = _clean_alnum(value)
    if len(cleaned) != 20 or not cleaned.isalnum() or not cleaned[18:20].isdigit():
        return False
    return _iso7064_mod97_10_valid(cleaned)


def validate_us_aba(value: str) -> bool:
    """Validate US ABA Routing Transit Number (9 digits, Federal Reserve prefix + weighted Mod-10)."""
    cleaned = _clean_alnum(value)
    if len(cleaned) != 9 or not cleaned.isdigit():
        return False
    prefix = int(cleaned[:2])
    valid_prefix = (
        (0 <= prefix <= 12) or (21 <= prefix <= 32) or (61 <= prefix <= 72) or prefix == 80
    )
    if not valid_prefix:
        return False
    d = [int(ch) for ch in cleaned]
    checksum = 3 * (d[0] + d[3] + d[6]) + 7 * (d[1] + d[4] + d[7]) + (d[2] + d[5] + d[8])
    return checksum % 10 == 0


def _clean_mrz_lines(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(line).strip().upper().replace(" ", "") for line in raw if str(line).strip()]
    if isinstance(raw, str):
        return [line.strip().upper().replace(" ", "") for line in raw.splitlines() if line.strip()]
    return []


def _parse_mrz_name(name_zone: str) -> tuple[str, str]:
    parts = name_zone.split("<<", 1)
    surname = parts[0].replace("<", " ").strip()
    given = parts[1].replace("<", " ").strip() if len(parts) > 1 else ""
    return " ".join(surname.split()), " ".join(given.split())


def _normalize_name_for_mrz(raw: str) -> str:
    decomposed = unicodedata.normalize("NFKD", raw)
    ascii_only = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    cleaned = re.sub(r"[^A-Z0-9\s]", " ", ascii_only.upper())
    return " ".join(cleaned.split())


def _parse_mrz_td3(lines: list[str]) -> _MrzGeometry:
    l1, l2 = lines[0][:44], lines[1][:44]
    surname, given = _parse_mrz_name(l1[5:44])
    is_visa = l1.startswith("V")
    checks: list[tuple[str, str, str]] = [
        ("document_number", l2[0:9], l2[9]),
        ("birth_date", l2[13:19], l2[19]),
        ("expiry_date", l2[21:27], l2[27]),
    ]
    if not is_visa:
        checks.append(("personal_number", l2[28:42], l2[42]))
        checks.append(("composite", l2[0:10] + l2[13:20] + l2[21:43], l2[43]))
    return _MrzGeometry(
        mrz_format="MRV-A" if is_visa else "TD3",
        doc_number=l2[0:9],
        birth_yymmdd=l2[13:19],
        expiry_yymmdd=l2[21:27],
        nationality=l2[10:13].replace("<", ""),
        sex=l2[20],
        surname=surname,
        given_names=given,
        name_field_len=39,
        checks=checks,
    )


def _extract_td1_doc_number(l1: str) -> tuple[str, str]:
    if l1[14] == "<" and l1[15:30].replace("<", ""):
        ext = l1[15:30].split("<", 1)[0]
        if len(ext) >= 2:
            return l1[5:14] + ext[:-1], ext[-1]
    return l1[5:14], l1[14]


def _parse_mrz_td1(lines: list[str]) -> _MrzGeometry:
    l1, l2, l3 = lines[0][:30], lines[1][:30], lines[2][:30]
    surname, given = _parse_mrz_name(l3[0:30])
    doc_num, doc_cd = _extract_td1_doc_number(l1)
    return _MrzGeometry(
        mrz_format="TD1",
        doc_number=doc_num,
        birth_yymmdd=l2[0:6],
        expiry_yymmdd=l2[8:14],
        nationality=l2[15:18].replace("<", ""),
        sex=l2[7],
        surname=surname,
        given_names=given,
        name_field_len=30,
        checks=[
            ("document_number", doc_num, doc_cd),
            ("birth_date", l2[0:6], l2[6]),
            ("expiry_date", l2[8:14], l2[14]),
            ("composite", l1[5:30] + l2[0:7] + l2[8:15] + l2[18:29], l2[29]),
        ],
    )


def _parse_mrz_td2(lines: list[str]) -> _MrzGeometry:
    l1, l2 = lines[0][:36], lines[1][:36]
    surname, given = _parse_mrz_name(l1[5:36])
    is_visa = l1.startswith("V")
    checks = [
        ("document_number", l2[0:9], l2[9]),
        ("birth_date", l2[13:19], l2[19]),
        ("expiry_date", l2[21:27], l2[27]),
    ]
    if not is_visa:
        checks.append(("composite", l2[0:10] + l2[13:20] + l2[21:35], l2[35]))
    return _MrzGeometry(
        mrz_format="MRV-B" if is_visa else "TD2",
        doc_number=l2[0:9],
        birth_yymmdd=l2[13:19],
        expiry_yymmdd=l2[21:27],
        nationality=l2[10:13].replace("<", ""),
        sex=l2[20],
        surname=surname,
        given_names=given,
        name_field_len=31,
        checks=checks,
    )


def _parse_mrz_geometry(lines: list[str]) -> _MrzGeometry | None:
    # 2x44: TD3 (Passport) or MRV-A (Visa Type A)
    if len(lines) == 2 and len(lines[0]) >= 44 and len(lines[1]) >= 44:
        return _parse_mrz_td3(lines)
    # 3x30: TD1 (ID Card)
    if len(lines) == 3 and all(len(line) >= 30 for line in lines):
        return _parse_mrz_td1(lines)
    # 2x36: TD2 (Travel Doc / ID Card) or MRV-B (Visa Type B)
    if len(lines) == 2 and all(len(line) >= 36 for line in lines):
        return _parse_mrz_td2(lines)
    return None


def _names_compatible(printed_norm: str, mrz_norm: str) -> bool:
    if not printed_norm or not mrz_norm:
        return True
    if printed_norm == mrz_norm:
        return True
    # Allow MRZ truncation at the end of a long name field
    if printed_norm.startswith(mrz_norm) and len(mrz_norm) >= 3:
        return True
    # Allow compound name spacing differences (e.g. DE LA CRUZ vs DELACRUZ)
    return printed_norm.replace(" ", "") == mrz_norm.replace(" ", "")


def _icao_codes(alpha2: str) -> frozenset[str]:
    """The MRZ codes an ISO 3166 alpha-2 country may use, or nothing for an unknown code."""
    alpha2 = _ISO2_ALIASES.get(alpha2, alpha2)
    country = pycountry.countries.get(alpha_2=alpha2)
    if country is None:
        return frozenset()
    return frozenset({country.alpha_3}) | _ICAO_EXTRA_CODES.get(alpha2, frozenset())


def _nationality_mismatch(printed: str, mrz: str) -> bool:
    """True only when the printed nationality code certainly differs from the MRZ one.

    A three-letter code is compared directly and a two-letter one through ISO 3166. Anything else
    (an unknown code, a word such as "FRANCAISE") is not judged.
    """
    if len(printed) == 3 and printed.isalpha():
        return printed != mrz
    codes = _icao_codes(printed) if len(printed) == 2 else frozenset()
    return bool(codes) and mrz not in codes


def _mrz_printed_mismatch(
    *,
    doc_name: str,
    mrz_format: str,
    field: str,
    title: str,
    detail: str,
    printed: str,
    mrz_value: str,
) -> FraudFinding:
    return FraudFinding(
        detector="identity",
        tier=2,
        code="MRZ_PRINTED_FIELD_MISMATCH",
        severity="critical",
        title=title,
        detail=detail,
        signal_class="hard",
        signal_family="identity_mrz",
        confidence=0.96,
        field_path=f"{doc_name}.{field}",
        evidence_data={
            "kind": "mrz_printed_mismatch",
            "mrz_format": mrz_format,
            "field": field,
            "printed": printed,
            "mrz": mrz_value,
        },
    )


def _check_mrz_printed_dates(
    geom: _MrzGeometry,
    doc_fields: dict[str, Any],
    doc_name: str,
    *,
    locale: str | None = None,
) -> list[FraudFinding]:
    findings: list[FraudFinding] = []
    for key, aliases, mrz_yymmdd in (
        ("expiry_date", ("expiry_date", "expiration_date"), geom.expiry_yymmdd),
        ("birth_date", ("birth_date", "date_of_birth", "dob"), geom.birth_yymmdd),
    ):
        parsed = parse_date(first_field(doc_fields, aliases), locale=locale)
        if parsed and mrz_yymmdd.isdigit() and parsed.strftime("%y%m%d") != mrz_yymmdd:
            findings.append(
                _mrz_printed_mismatch(
                    doc_name=doc_name,
                    mrz_format=geom.mrz_format,
                    field=key,
                    title=f"Printed {key} differs from MRZ",
                    detail=(
                        f"[{doc_name}] Printed date '{parsed.isoformat()}' does not match "
                        f"MRZ '{mrz_yymmdd}'."
                    ),
                    printed=parsed.isoformat(),
                    mrz_value=mrz_yymmdd,
                )
            )
    return findings


def _check_mrz_printed_name(
    *,
    geom: _MrzGeometry,
    doc_fields: dict[str, Any],
    doc_name: str,
    field: str,
    aliases: tuple[str, ...],
    mrz_name: str,
    title: str,
    label: str,
) -> FraudFinding | None:
    printed = str(first_field(doc_fields, aliases) or "")
    if not printed or not mrz_name:
        return None
    if _names_compatible(_normalize_name_for_mrz(printed), _normalize_name_for_mrz(mrz_name)):
        return None
    return _mrz_printed_mismatch(
        doc_name=doc_name,
        mrz_format=geom.mrz_format,
        field=field,
        title=title,
        detail=f"[{doc_name}] Printed {label} '{printed}' != MRZ '{mrz_name}'.",
        printed=printed,
        mrz_value=mrz_name,
    )


def _check_mrz_printed_fields(
    geom: _MrzGeometry,
    doc_fields: dict[str, Any],
    doc_name: str,
    *,
    locale: str | None = None,
) -> list[FraudFinding]:
    findings: list[FraudFinding] = []

    printed_doc = (
        str(first_field(doc_fields, ("document_number", "passport_number", "id_number")) or "")
        .strip()
        .upper()
    )
    cleaned_mrz_doc = geom.doc_number.replace("<", "")
    if cleaned_mrz_doc and printed_doc and re.sub(r"[\s\-]", "", printed_doc) != cleaned_mrz_doc:
        findings.append(
            _mrz_printed_mismatch(
                doc_name=doc_name,
                mrz_format=geom.mrz_format,
                field="document_number",
                title="Printed document number differs from MRZ",
                detail=f"[{doc_name}] Printed '{printed_doc}' != MRZ '{cleaned_mrz_doc}'.",
                printed=printed_doc,
                mrz_value=cleaned_mrz_doc,
            )
        )

    findings.extend(_check_mrz_printed_dates(geom, doc_fields, doc_name, locale=locale))

    printed_nat = (
        str(first_field(doc_fields, ("nationality", "nationality_code")) or "").strip().upper()
    )
    if printed_nat and geom.nationality and _nationality_mismatch(printed_nat, geom.nationality):
        findings.append(
            _mrz_printed_mismatch(
                doc_name=doc_name,
                mrz_format=geom.mrz_format,
                field="nationality",
                title="Printed nationality differs from MRZ",
                detail=f"[{doc_name}] Printed nationality '{printed_nat}' != MRZ '{geom.nationality}'.",
                printed=printed_nat,
                mrz_value=geom.nationality,
            )
        )

    surname_err = _check_mrz_printed_name(
        geom=geom,
        doc_fields=doc_fields,
        doc_name=doc_name,
        field="surname",
        aliases=("surname", "last_name", "family_name"),
        mrz_name=geom.surname,
        title="Printed surname differs from MRZ",
        label="surname",
    )
    if surname_err is not None:
        findings.append(surname_err)

    given_err = _check_mrz_printed_name(
        geom=geom,
        doc_fields=doc_fields,
        doc_name=doc_name,
        field="given_names",
        aliases=("given_names", "first_name", "given_name"),
        mrz_name=geom.given_names,
        title="Printed given names differ from MRZ",
        label="given names",
    )
    if given_err is not None:
        findings.append(given_err)

    return findings


def validate_mrz_lines(
    lines: list[str],
    doc_fields: dict[str, Any],
    *,
    doc_name: str = "document",
    locale: str | None = None,
) -> list[FraudFinding]:
    """Validate ICAO 9303 MRZ check digits (TD1/TD2/TD3/MRV-A/MRV-B) and printed fields."""
    geom = _parse_mrz_geometry(lines)
    if geom is None:
        return [
            FraudFinding(
                detector="identity",
                tier=2,
                code="MRZ_FORMAT_INVALID",
                severity="high",
                title="Unrecognized ICAO 9303 MRZ geometry",
                detail=f"[{doc_name}] MRZ has {len(lines)} line(s) with lengths {[len(x) for x in lines]}.",
                signal_class="corroborating",
                signal_family="identity_mrz",
                confidence=0.85,
                field_path=f"{doc_name}.mrz",
                evidence_data={
                    "kind": "mrz_format_invalid",
                    "line_count": len(lines),
                    "line_lengths": [len(x) for x in lines],
                },
            )
        ]

    findings: list[FraudFinding] = []
    for label, segment, expected_digit in geom.checks:
        if expected_digit == "<" and set(segment) == {"<"}:
            continue
        actual_digit = compute_mrz_check_digit(segment)
        if actual_digit != expected_digit:
            findings.append(
                FraudFinding(
                    detector="identity",
                    tier=2,
                    code="MRZ_CHECK_DIGIT_FAILED",
                    severity="critical",
                    title="ICAO 9303 MRZ check digit mismatch",
                    detail=(
                        f"[{doc_name}] MRZ ({geom.mrz_format}) {label} check digit expected "
                        f"'{actual_digit}' but found '{expected_digit}'."
                    ),
                    signal_class="hard",
                    signal_family="identity_mrz",
                    confidence=0.96,
                    field_path=f"{doc_name}.mrz",
                    evidence_data={
                        "kind": "mrz_check_digit_failed",
                        "mrz_format": geom.mrz_format,
                        "segment": label,
                        "expected_digit": actual_digit,
                        "found_digit": expected_digit,
                    },
                )
            )

    findings.extend(_check_mrz_printed_fields(geom, doc_fields, doc_name, locale=locale))
    return findings


def _infer_region_hint(fields: dict[str, Any], *, region_fallback: str | None = None) -> str | None:
    raw_cc = first_field(fields, ("country", "country_code", "bank_country", "issuer_country"))
    if isinstance(raw_cc, str) and len(raw_cc.strip()) == 2 and raw_cc.strip().isalpha():
        return raw_cc.strip().upper()
    iban = first_field(fields, ("iban", "account_iban", "bank_iban"))
    if isinstance(iban, str):
        cleaned = iban.strip().replace(" ", "").upper()
        if len(cleaned) >= 15 and cleaned[:2].isalpha():
            return cleaned[:2]
    return region_fallback


def _validate_single_phone(
    doc_name: str, key: str, val: str, region_hint: str | None
) -> FraudFinding | None:
    stripped = val.strip()
    parse_region = None if stripped.startswith("+") else region_hint
    if parse_region is None and not stripped.startswith("+"):
        return None
    try:
        num = phonenumbers.parse(stripped, parse_region)
        if phonenumbers.is_valid_number(num):
            return None
        return FraudFinding(
            detector="identity",
            tier=2,
            code="INVALID_PHONE",
            severity="low",
            title="Invalid phone number for region",
            detail=f"[{doc_name}.{key}] '{val}' failed regional libphonenumber validation.",
            signal_class="contextual",
            signal_family="identity_contact",
            confidence=0.60,
            field_path=f"{doc_name}.{key}",
            evidence_data={
                "kind": "invalid_phone",
                "value": val,
                "region_hint": parse_region,
            },
        )
    except phonenumbers.NumberParseException as exc:
        return FraudFinding(
            detector="identity",
            tier=2,
            code="INVALID_PHONE",
            severity="low",
            title="Malformed phone number",
            detail=f"[{doc_name}.{key}] could not parse '{val}': {exc}.",
            signal_class="contextual",
            signal_family="identity_contact",
            confidence=0.60,
            field_path=f"{doc_name}.{key}",
            evidence_data={
                "kind": "invalid_phone",
                "value": val,
                "region_hint": parse_region,
            },
        )


@dataclass(frozen=True, slots=True)
class _TaxIdRule:
    aliases: frozenset[str]
    validator: Callable[[str], bool]
    code: str
    title: str
    failure_desc: str
    id_type: str


_TAX_ID_RULES: tuple[_TaxIdRule, ...] = (
    _TaxIdRule(
        aliases=frozenset({"siren", "fr_siren", "siren_number"}),
        validator=validate_fr_siren,
        code="INVALID_SIREN",
        title="Invalid French SIREN checksum",
        failure_desc="failed 9-digit SIREN Luhn validation.",
        id_type="FR_SIREN",
    ),
    _TaxIdRule(
        aliases=frozenset({"siret", "fr_siret", "siret_number", "employer_siret"}),
        validator=validate_fr_siret,
        code="INVALID_SIRET",
        title="Invalid French SIRET checksum",
        failure_desc="failed 14-digit SIRET validation.",
        id_type="FR_SIRET",
    ),
    _TaxIdRule(
        aliases=frozenset({"fr_tva", "tva_number", "numero_tva", "tva_intracom"}),
        validator=validate_fr_tva,
        code="INVALID_FR_TVA",
        title="Invalid French VAT (TVA) number",
        failure_desc="failed FR TVA Mod-97/SIREN validation.",
        id_type="FR_TVA",
    ),
    _TaxIdRule(
        aliases=frozenset({"nir", "insee", "fr_nir", "numero_secu", "social_security_fr"}),
        validator=validate_fr_nir,
        code="INVALID_FR_NIR",
        title="Invalid French NIR/INSEE social security number",
        failure_desc="failed NIR Mod-97-97 key validation.",
        id_type="FR_NIR",
    ),
    _TaxIdRule(
        aliases=frozenset({"lei", "lei_code", "legal_entity_identifier"}),
        validator=validate_lei,
        code="INVALID_LEI",
        title="Invalid ISO 17442 LEI checksum",
        failure_desc="failed ISO 17442 Mod 97-10 validation.",
        id_type="ISO_17442_LEI",
    ),
    _TaxIdRule(
        aliases=frozenset({"aba", "aba_routing", "routing_number", "aba_number"}),
        validator=validate_us_aba,
        code="INVALID_ABA_ROUTING",
        title="Invalid US ABA routing number checksum",
        failure_desc="failed 9-digit ABA weighted Mod-10 check.",
        id_type="US_ABA",
    ),
)

_EU_VAT_ALIASES = frozenset({"eu_vat", "vat_number", "vat_id", "ust_idnr", "tax_id"})
_BIC_FIELD_KEYS = frozenset({"bic", "swift", "swift_code", "bic_code"})
_PHONE_KEY_TOKENS = ("phone", "mobile", "tel")


def _check_eu_vat_field(doc_name: str, key: str, val: str) -> FraudFinding | None:
    cleaned = _clean_alnum(val)
    if len(cleaned) < 2 or cleaned[:2] not in _SUPPORTED_EU_VAT_PREFIXES:
        return None
    if validate_eu_vat(val):
        return None
    return FraudFinding(
        detector="identity",
        tier=2,
        code="INVALID_EU_VAT",
        severity="high",
        title="Invalid EU VAT identifier checksum",
        detail=f"[{doc_name}.{key}] '{val}' failed {cleaned[:2]} VAT checksum validation.",
        signal_class="corroborating",
        signal_family="identity_tax_id",
        confidence=0.90,
        field_path=f"{doc_name}.{key}",
        evidence_data={
            "kind": "tax_id_checksum_failed",
            "id_type": f"EU_VAT_{cleaned[:2]}",
            "value": val,
        },
    )


def _validate_tax_id_field(doc_name: str, key: str, val: str) -> FraudFinding | None:
    k_lower = key.lower()
    if k_lower in _EU_VAT_ALIASES:
        return _check_eu_vat_field(doc_name, key, val)
    for rule in _TAX_ID_RULES:
        if k_lower not in rule.aliases:
            continue
        if rule.validator(val):
            return None
        return FraudFinding(
            detector="identity",
            tier=2,
            code=rule.code,
            severity="high",
            title=rule.title,
            detail=f"[{doc_name}.{key}] '{val}' {rule.failure_desc}",
            signal_class="corroborating",
            signal_family="identity_tax_id",
            confidence=0.90,
            field_path=f"{doc_name}.{key}",
            evidence_data={
                "kind": "tax_id_checksum_failed",
                "id_type": rule.id_type,
                "value": val,
            },
        )
    return None


def _check_tax_and_company_ids(doc_name: str, fields: dict[str, Any]) -> list[FraudFinding]:
    findings: list[FraudFinding] = []
    for key, val in fields.items():
        if not isinstance(val, str) or not val.strip():
            continue
        finding = _validate_tax_id_field(doc_name, key, val)
        if finding is not None:
            findings.append(finding)
    return findings


def _parse_iban_field(
    doc_name: str, key: str, val: str, current: IBAN | None
) -> tuple[IBAN | None, list[FraudFinding]]:
    try:
        return IBAN(val), []
    except Exception as exc:
        return current, [
            FraudFinding(
                detector="identity",
                tier=2,
                code="INVALID_IBAN",
                severity="high",
                title="Invalid IBAN checksum or structure",
                detail=f"[{doc_name}.{key}] {exc}",
                signal_class="corroborating",
                signal_family="identity_banking",
                confidence=0.90,
                field_path=f"{doc_name}.{key}",
                evidence_data={"kind": "invalid_iban", "value": val, "error": str(exc)},
            )
        ]


def _parse_bic_field(
    doc_name: str, key: str, val: str, current: BIC | None
) -> tuple[BIC | None, list[FraudFinding]]:
    try:
        return BIC(val), []
    except Exception as exc:
        return current, [
            FraudFinding(
                detector="identity",
                tier=2,
                code="INVALID_BIC",
                severity="medium",
                title="Invalid ISO 9362 BIC/SWIFT code",
                detail=f"[{doc_name}.{key}] {exc}",
                signal_class="corroborating",
                signal_family="identity_banking",
                confidence=0.82,
                field_path=f"{doc_name}.{key}",
                evidence_data={"kind": "invalid_bic", "value": val, "error": str(exc)},
            )
        ]


def _is_phone_key(k_lower: str) -> bool:
    return any(tok in k_lower for tok in _PHONE_KEY_TOKENS)


def _validate_phone_field(
    doc_name: str, key: str, val: str, region_hint: str | None
) -> list[FraudFinding]:
    phone_err = _validate_single_phone(doc_name, key, val, region_hint)
    return [phone_err] if phone_err is not None else []


def _scan_banking_and_contact_fields(
    doc_name: str, fields: dict[str, Any], region_hint: str | None
) -> tuple[IBAN | None, BIC | None, str, list[FraudFinding]]:
    findings: list[FraudFinding] = []
    parsed_iban: IBAN | None = None
    parsed_bic: BIC | None = None
    iban_key = "iban"

    for key, val in fields.items():
        if not isinstance(val, str) or not val.strip():
            continue
        k_lower = key.lower()
        if "iban" in k_lower:
            iban_key = key
            parsed_iban, errs = _parse_iban_field(doc_name, key, val, parsed_iban)
            findings.extend(errs)
        elif k_lower in _BIC_FIELD_KEYS:
            parsed_bic, errs = _parse_bic_field(doc_name, key, val, parsed_bic)
            findings.extend(errs)
        elif _is_phone_key(k_lower):
            findings.extend(_validate_phone_field(doc_name, key, val, region_hint))

    return parsed_iban, parsed_bic, iban_key, findings


def _check_iban_bic_consistency(
    doc_name: str,
    iban_key: str,
    parsed_iban: IBAN | None,
    parsed_bic: BIC | None,
) -> list[FraudFinding]:
    if parsed_iban is None or parsed_bic is None:
        return []
    if parsed_iban.bic and str(parsed_iban.bic)[:8] != str(parsed_bic)[:8]:
        return [
            FraudFinding(
                detector="identity",
                tier=2,
                code="IBAN_BIC_MISMATCH",
                severity="high",
                title="IBAN bank code conflicts with declared BIC",
                detail=f"[{doc_name}] IBAN maps to '{parsed_iban.bic}' != '{parsed_bic}'.",
                signal_class="corroborating",
                signal_family="identity_banking",
                confidence=0.90,
                field_path=f"{doc_name}.{iban_key}",
                evidence_data={
                    "kind": "iban_bic_mismatch",
                    "iban": str(parsed_iban),
                    "expected_bic": str(parsed_iban.bic),
                    "declared_bic": str(parsed_bic),
                },
            )
        ]
    if (
        parsed_iban.country_code
        and parsed_bic.country_code
        and parsed_iban.country_code != parsed_bic.country_code
    ):
        return [
            FraudFinding(
                detector="identity",
                tier=2,
                code="IBAN_BIC_MISMATCH",
                severity="high",
                title="IBAN country code conflicts with declared BIC country",
                detail=(
                    f"[{doc_name}] IBAN country '{parsed_iban.country_code}' != "
                    f"BIC country '{parsed_bic.country_code}'."
                ),
                signal_class="corroborating",
                signal_family="identity_banking",
                confidence=0.88,
                field_path=f"{doc_name}.{iban_key}",
                evidence_data={
                    "kind": "iban_bic_mismatch",
                    "iban_country": parsed_iban.country_code,
                    "bic_country": parsed_bic.country_code,
                },
            )
        ]
    return []


def analyze_identity(
    doc_name: str,
    fields: dict[str, Any],
    *,
    policy: FraudPolicy | None = None,
    locale: str | None = None,
) -> list[FraudFinding]:
    """Run IBAN/BIC, regional phone, ICAO 9303 MRZ, and national tax/company ID validators."""
    _ = policy
    region_hint = _infer_region_hint(fields, region_fallback=locale_to_country_code(locale))
    parsed_iban, parsed_bic, iban_key, findings = _scan_banking_and_contact_fields(
        doc_name, fields, region_hint
    )
    findings.extend(_check_iban_bic_consistency(doc_name, iban_key, parsed_iban, parsed_bic))
    findings.extend(_check_tax_and_company_ids(doc_name, fields))

    mrz_lines = _clean_mrz_lines(first_field(fields, ("mrz", "mrz_lines", "machine_readable_zone")))
    if mrz_lines:
        findings.extend(validate_mrz_lines(mrz_lines, fields, doc_name=doc_name, locale=locale))

    return findings
