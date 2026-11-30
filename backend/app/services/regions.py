"""Region reference list: Indian states and union territories (subdivision codes as in ISO 3166-2:IN after the 2023
update, e.g. IN-TG Telangana, IN-CG Chhattisgarh, IN-UK Uttarakhand, IN-OD Odisha). International regions are added
here as countries when DealsMart sells there; none is active today.

This list only *names* regions. Whether a region is served is decided by branches (local delivery areas) and
shipping lanes, never by its presence here.
"""
REGIONS: dict[str, dict] = {code: {"code": code, "name": name, "country": "IN", "kind": kind} for code, name, kind in (
    ("IN-AP", "Andhra Pradesh", "state"), ("IN-AR", "Arunachal Pradesh", "state"), ("IN-AS", "Assam", "state"),
    ("IN-BR", "Bihar", "state"), ("IN-CG", "Chhattisgarh", "state"), ("IN-GA", "Goa", "state"), ("IN-GJ", "Gujarat", "state"),
    ("IN-HR", "Haryana", "state"), ("IN-HP", "Himachal Pradesh", "state"), ("IN-JH", "Jharkhand", "state"),
    ("IN-KA", "Karnataka", "state"), ("IN-KL", "Kerala", "state"), ("IN-MP", "Madhya Pradesh", "state"),
    ("IN-MH", "Maharashtra", "state"), ("IN-MN", "Manipur", "state"), ("IN-ML", "Meghalaya", "state"), ("IN-MZ", "Mizoram", "state"),
    ("IN-NL", "Nagaland", "state"), ("IN-OD", "Odisha", "state"), ("IN-PB", "Punjab", "state"), ("IN-RJ", "Rajasthan", "state"),
    ("IN-SK", "Sikkim", "state"), ("IN-TN", "Tamil Nadu", "state"), ("IN-TG", "Telangana", "state"), ("IN-TR", "Tripura", "state"),
    ("IN-UP", "Uttar Pradesh", "state"), ("IN-UK", "Uttarakhand", "state"), ("IN-WB", "West Bengal", "state"),
    ("IN-AN", "Andaman and Nicobar Islands", "union_territory"), ("IN-CH", "Chandigarh", "union_territory"),
    ("IN-DH", "Dadra and Nagar Haveli and Daman and Diu", "union_territory"), ("IN-DL", "Delhi", "union_territory"),
    ("IN-JK", "Jammu and Kashmir", "union_territory"), ("IN-LA", "Ladakh", "union_territory"),
    ("IN-LD", "Lakshadweep", "union_territory"), ("IN-PY", "Puducherry", "union_territory"),
)}
NATIONAL = "IN"

# older / alternative codes and names still found in addresses and region records
_ALIASES = {"TS": "IN-TG", "CT": "IN-CG", "UT": "IN-UK", "OR": "IN-OD", "DN": "IN-DH", "DD": "IN-DH",
            "ORISSA": "IN-OD", "PONDICHERRY": "IN-PY", "UTTARANCHAL": "IN-UK", "NEW DELHI": "IN-DL", "NCT OF DELHI": "IN-DL"}
_BY_NAME = {r["name"].upper(): code for code, r in REGIONS.items()}

LANGUAGES = {"en", "hi", "te", "ta", "kn", "ml", "mr", "gu", "bn", "pa", "or", "as", "ur", "kok", "ks", "sd", "ne", "mai", "sa"}


def resolve(value: str | None) -> str | None:
    """Region code for a code ("IN-KL", "KL", "TS") or a name ("Kerala", "orissa"); None if it is not a known region."""
    if not value:
        return None
    v = " ".join(value.strip().upper().replace(".", "").split())
    if v in REGIONS:
        return v
    if f"IN-{v}" in REGIONS:
        return f"IN-{v}"
    return _ALIASES.get(v) or _BY_NAME.get(v)


def require(value: str | None, field: str = "region") -> str:
    from app.services.transfers import TransferError
    code = resolve(value)
    if code is None:
        raise TransferError(422, f"Unknown {field}: {value!r}")
    return code


def name(code: str | None) -> str | None:
    return REGIONS[code]["name"] if code in REGIONS else None
