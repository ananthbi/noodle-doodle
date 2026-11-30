"""Recognize a US state or Canadian province in merchant text ("Aurora, IL", "Halifax, Nova
Scotia").

Geography facts, not policy: whether a country is supported is decided by the region pack. Used
by the offline extractor when no country keyword matched.
"""

from __future__ import annotations

import re

US_STATES: dict[str, str] = {
    "AL": "alabama", "AK": "alaska", "AZ": "arizona", "AR": "arkansas", "CA": "california",
    "CO": "colorado", "CT": "connecticut", "DE": "delaware", "DC": "district of columbia",
    "FL": "florida", "GA": "georgia", "HI": "hawaii", "ID": "idaho", "IL": "illinois",
    "IN": "indiana", "IA": "iowa", "KS": "kansas", "KY": "kentucky", "LA": "louisiana",
    "ME": "maine", "MD": "maryland", "MA": "massachusetts", "MI": "michigan", "MN": "minnesota",
    "MS": "mississippi", "MO": "missouri", "MT": "montana", "NE": "nebraska", "NV": "nevada",
    "NH": "new hampshire", "NJ": "new jersey", "NM": "new mexico", "NY": "new york",
    "NC": "north carolina", "ND": "north dakota", "OH": "ohio", "OK": "oklahoma", "OR": "oregon",
    "PA": "pennsylvania", "RI": "rhode island", "SC": "south carolina", "SD": "south dakota",
    "TN": "tennessee", "TX": "texas", "UT": "utah", "VT": "vermont", "VA": "virginia",
    "WA": "washington", "WV": "west virginia", "WI": "wisconsin", "WY": "wyoming",
}  # fmt: skip

CA_PROVINCES: dict[str, str] = {
    "AB": "alberta", "BC": "british columbia", "MB": "manitoba", "NB": "new brunswick",
    "NL": "newfoundland and labrador", "NS": "nova scotia", "NT": "northwest territories",
    "NU": "nunavut", "ON": "ontario", "PE": "prince edward island", "QC": "quebec",
    "SK": "saskatchewan", "YT": "yukon",
}  # fmt: skip

# "City, ST" with an upper-case two-letter code, optionally followed by a ZIP or postal code.
# Upper case and the comma are required so ordinary words ("in", "or", "me") never count.
_CODE_RX = re.compile(
    r",\s*([A-Z]{2})(?=\s*(?:\d{5}(?:-\d{4})?|[A-Z]\d[A-Z]\s?\d[A-Z]\d)?(?:$|[\s.,;:!?)]))"
)


#: State names that are also sovereign countries. "Tbilisi, Georgia" is not in the US, so these
#: count only through the "City, ST" code path ("Atlanta, GA").
AMBIGUOUS_NAMES = frozenset({"georgia"})


def _name_rx(names: dict[str, str]) -> re.Pattern[str]:
    # Names are matched only as whole words; the "City, ST" code path above is the precise one.
    alts = sorted((n for n in names.values() if n not in AMBIGUOUS_NAMES), key=len, reverse=True)
    return re.compile(r"(?<![a-z])(" + "|".join(re.escape(a) for a in alts) + r")(?![a-z])")


_US_NAME_RX = _name_rx(US_STATES)
_CA_NAME_RX = _name_rx(CA_PROVINCES)


def country_from_location(text: str) -> str | None:
    """ISO country for a US state or Canadian province in ``text``; None if none or both."""
    found: set[str] = set()
    for code in _CODE_RX.findall(text or ""):
        if code in US_STATES:
            found.add("US")
        elif code in CA_PROVINCES:
            found.add("CA")
    lower = (text or "").lower()
    if _US_NAME_RX.search(lower):
        found.add("US")
    if _CA_NAME_RX.search(lower):
        found.add("CA")
    return found.pop() if len(found) == 1 else None
