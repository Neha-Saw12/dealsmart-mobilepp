"""Bulk product import (CSV / XLSX): upload -> structure + row validation -> preview -> confirm mode -> async -> results.

Safety:
  * size / row limits; CSV must be UTF-8; XLSX is read with a bounded, dependency-free reader (zip-bomb and entry
    limits, macro-enabled workbooks refused, only cell values are read: formulas are never evaluated);
  * text cells that look like spreadsheet formulas (= + @ TAB CR prefixes) are rejected per row;
  * nothing is written until an authorized user confirms; update / upsert need `allow_overwrite` explicitly;
  * processing runs once per job (row lock + status), each row in a savepoint, and SKU codes / barcodes are unique
    per org in the database, so retries or concurrent imports can never create duplicate SKUs.
"""
import base64
import binascii
import csv
import hashlib
import io
import re
import zipfile
from decimal import Decimal, InvalidOperation
from xml.etree import ElementTree as ET

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import Category, ImportStatus, Product, ProductImport, ProductStatus, Sku, User
from app.models.common import utcnow
from app.services import audit, catalog, outbox
from app.services.transfers import TransferError

TOPIC_IMPORT = "catalog.import"
REQUIRED = ("sku_code", "product_name", "category_slug", "price")
COLUMNS = REQUIRED + ("currency", "barcode", "tax_rate_pct", "description", "status", "attributes", "weight_kg", "volume_m3", "units_per_pallet")
FORMULA = ("=", "+", "@", "\t", "\r")
BARCODE = re.compile(r"^[0-9A-Za-z-]{4,64}$")
SKU_CODE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}$")
NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
ERRORS_KEPT = 1000


# --- parsing -----------------------------------------------------------------------------------------------------

def _read_csv(data: bytes) -> list[list[str]]:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise TransferError(422, "CSV files must be UTF-8 encoded")
    return [row for row in csv.reader(io.StringIO(text))]


def _read_xlsx(data: bytes) -> list[list[str]]:
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise TransferError(422, "The file is not a valid XLSX workbook")
    infos = z.infolist()
    if len(infos) > 200 or sum(i.file_size for i in infos) > 50_000_000:
        raise TransferError(422, "Workbook is too large when uncompressed")
    names = {i.filename for i in infos}
    if any(n.lower().endswith("vbaproject.bin") for n in names) or b"macroEnabled" in z.read("[Content_Types].xml"):
        raise TransferError(422, "Macro-enabled workbooks are not accepted")
    shared: list[str] = []
    if "xl/sharedStrings.xml" in names:
        for si in ET.fromstring(z.read("xl/sharedStrings.xml")).iter(f"{NS}si"):
            shared.append("".join(t.text or "" for t in si.iter(f"{NS}t")))
    sheet = "xl/worksheets/sheet1.xml"
    if sheet not in names:
        raise TransferError(422, "The workbook has no first worksheet")
    rows: list[list[str]] = []
    for r in ET.fromstring(z.read(sheet)).iter(f"{NS}row"):
        cells: dict[int, str] = {}
        for c in r.iter(f"{NS}c"):
            ref = c.get("r", "")
            col = 0
            for ch in re.match(r"[A-Z]*", ref).group(0):
                col = col * 26 + ord(ch) - 64
            t, v = c.get("t"), c.find(f"{NS}v")
            if t == "s" and v is not None:
                val = shared[int(v.text)] if v.text and int(v.text) < len(shared) else ""
            elif t == "inlineStr":
                val = "".join(x.text or "" for x in c.iter(f"{NS}t"))
            else:
                val = v.text if v is not None and v.text is not None else ""    # cached value; formulas are not evaluated
            cells[max(col - 1, 0)] = val
        rows.append([cells.get(i, "") for i in range(max(cells) + 1)] if cells else [])
    return rows


def parse(file_name: str, data: bytes) -> tuple[str, list[list[str]]]:
    if not data or len(data) > settings.max_import_bytes:
        raise TransferError(422, f"Import files must be between 1 byte and {settings.max_import_bytes // 1_000_000} MB")
    if data[:4] == b"PK\x03\x04":
        return "xlsx", _read_xlsx(data)
    if file_name.lower().endswith((".xlsx", ".xlsm", ".xls")):
        raise TransferError(422, "The file is not a valid XLSX workbook")
    if b"\x00" in data[:4096]:
        raise TransferError(422, "Binary files are not accepted; upload CSV (UTF-8) or XLSX")
    return "csv", _read_csv(data)


# --- validation --------------------------------------------------------------------------------------------------

def _dec(v: str, field: str, errs: list, lo: Decimal | None = None, hi: Decimal | None = None, places: int = 2, positive=False):
    if v == "":
        return None
    try:
        d = Decimal(v)
    except InvalidOperation:
        errs.append((field, "must be a number"))
        return None
    if not d.is_finite() or d.as_tuple().exponent < -places:
        errs.append((field, f"must have at most {places} decimals"))
    elif positive and d <= 0:
        errs.append((field, "must be greater than 0"))
    elif (lo is not None and d < lo) or (hi is not None and d > hi):
        errs.append((field, f"must be between {lo} and {hi}"))
    return d


def validate(db: Session, org_id: int, table: list[list[str]]) -> tuple[list[dict], list[dict]]:
    if not table or not any(table[0]):
        raise TransferError(422, "The file is empty")
    header = [h.strip().lower() for h in table[0]]
    missing = [c for c in REQUIRED if c not in header]
    unknown = [h for h in header if h and h not in COLUMNS]
    if missing or unknown:
        raise TransferError(422, {"message": "Unexpected columns", "missing": missing, "unknown": unknown, "expected": list(COLUMNS)})
    body = [r for r in table[1:] if any(c.strip() for c in r)]
    if len(body) > settings.max_import_rows:
        raise TransferError(422, f"At most {settings.max_import_rows} rows per import")
    cats = dict(db.execute(select(Category.slug, Category.id).where(Category.org_id == org_id)).all())
    rows, errors, seen_codes, seen_barcodes = [], [], {}, {}
    for n, raw in enumerate(body, start=2):
        cell = {h: (raw[i].strip() if i < len(raw) else "") for i, h in enumerate(header) if h}
        errs: list[tuple[str, str]] = []
        for k, v in cell.items():
            if v.startswith(FORMULA) and k not in ("price", "tax_rate_pct", "weight_kg", "volume_m3", "units_per_pallet"):
                errs.append((k, "formula-like values are not allowed"))
        for k in REQUIRED:
            if not cell.get(k):
                errs.append((k, "is required"))
        code = cell.get("sku_code", "")
        if code and not SKU_CODE.match(code):
            errs.append(("sku_code", "use letters, digits and . _ / - (max 100)"))
        if code in seen_codes:
            errs.append(("sku_code", f"duplicate of row {seen_codes[code]}"))
        seen_codes.setdefault(code, n)
        barcode = cell.get("barcode", "")
        if barcode:
            if not BARCODE.match(barcode):
                errs.append(("barcode", "4-64 letters, digits or -"))
            if barcode in seen_barcodes:
                errs.append(("barcode", f"duplicate of row {seen_barcodes[barcode]}"))
            seen_barcodes.setdefault(barcode, n)
        if cell.get("category_slug") and cell["category_slug"] not in cats:
            errs.append(("category_slug", "unknown category in your organization"))
        price = _dec(cell.get("price", ""), "price", errs, lo=Decimal(0), hi=Decimal("9999999999.99"))
        currency = (cell.get("currency") or settings.catalog_currency).upper()
        if currency != settings.catalog_currency:
            errs.append(("currency", f"must be {settings.catalog_currency}"))
        tax = _dec(cell.get("tax_rate_pct", ""), "tax_rate_pct", errs, lo=Decimal(0), hi=Decimal(100))
        weight = _dec(cell.get("weight_kg", ""), "weight_kg", errs, places=4, positive=True)
        volume = _dec(cell.get("volume_m3", ""), "volume_m3", errs, places=6, positive=True)
        upp = cell.get("units_per_pallet", "")
        if upp and (not upp.isdigit() or int(upp) <= 0):
            errs.append(("units_per_pallet", "must be a positive whole number"))
        status = (cell.get("status") or "draft").lower()
        if status not in ("draft", "active", "archived"):
            errs.append(("status", "must be draft, active or archived"))
        attrs = {}
        for part in filter(None, (cell.get("attributes") or "").split(";")):
            if "=" not in part:
                errs.append(("attributes", "use key=value;key=value"))
                break
            k, v = part.split("=", 1)
            attrs[k.strip()[:50]] = v.strip()[:100]
        if len(cell.get("product_name", "")) > 300 or len(cell.get("description", "")) > 5000:
            errs.append(("product_name", "too long"))
        for f, msg in errs:
            errors.append({"row": n, "field": f, "message": msg, "sku_code": code})
        rows.append({"row": n, "valid": not errs, "sku_code": code, "product_name": cell.get("product_name", ""),
                     "category_slug": cell.get("category_slug", ""), "category_id": cats.get(cell.get("category_slug", "")),
                     "price": str(price) if price is not None else None, "currency": currency, "barcode": barcode or None,
                     "tax_rate_pct": str(tax) if tax is not None else None, "description": cell.get("description") or None,
                     "status": status, "attributes": attrs, "weight_kg": str(weight) if weight else None,
                     "volume_m3": str(volume) if volume else None, "units_per_pallet": int(upp) if upp.isdigit() and int(upp) > 0 else None})
    # database-level checks (org ownership of existing SKUs / barcodes)
    codes = [r["sku_code"] for r in rows if r["sku_code"]]
    existing = dict(db.execute(select(Sku.code, Sku.id).where(Sku.org_id == org_id, Sku.code.in_(codes))).all()) if codes else {}
    barcodes = [r["barcode"] for r in rows if r["barcode"]]
    taken = dict(db.execute(select(Sku.barcode, Sku.code).where(Sku.org_id == org_id, Sku.barcode.in_(barcodes))).all()) if barcodes else {}
    for r in rows:
        r["exists"] = r["sku_code"] in existing
        if r["barcode"] and r["barcode"] in taken and taken[r["barcode"]] != r["sku_code"]:
            errors.append({"row": r["row"], "field": "barcode", "message": f"already used by SKU {taken[r['barcode']]}", "sku_code": r["sku_code"]})
            r["valid"] = False
    return rows, errors


def create_import(db: Session, user: User, file_name: str, b64: str) -> ProductImport:
    try:
        data = base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError):
        raise TransferError(422, "File data is not valid base64")
    fmt, table = parse(file_name, data)
    rows, errors = validate(db, user.org_id, table)
    sha = hashlib.sha256(data).hexdigest()
    job = ProductImport(org_id=user.org_id, created_by=user.id, file_name=file_name[:200], file_sha256=sha, file_format=fmt,
                        status=ImportStatus.VALIDATED, total_rows=len(rows), valid_rows=sum(r["valid"] for r in rows),
                        error_rows=len({e["row"] for e in errors}), rows=rows, errors=errors[:ERRORS_KEPT])
    db.add(job)
    db.flush()
    previous = db.scalar(select(func.count(ProductImport.id)).where(ProductImport.org_id == user.org_id, ProductImport.file_sha256 == sha,
                                                                     ProductImport.status == ImportStatus.DONE))
    job.result = {"previously_imported": previous}
    audit.record(db, user, user.org_id, "catalog.import_uploaded", "product_import", job.id,
                 data={"file": job.file_name, "rows": job.total_rows, "errors": job.error_rows})
    return job


def confirm(db: Session, user: User, import_id: int, mode: str, allow_overwrite: bool) -> ProductImport:
    job = catalog.owned(db, ProductImport, import_id, user.org_id, "Import", lock=True)
    if job.status != ImportStatus.VALIDATED:
        if job.mode == mode:
            return job                      # retried confirmation: idempotent
        raise TransferError(409, f"This import is already {job.status.value}")
    if mode not in ("create", "update", "upsert"):
        raise TransferError(422, "Mode must be create, update or upsert")
    if mode in ("update", "upsert") and not allow_overwrite:
        raise TransferError(422, "Updating existing products needs explicit confirmation (allow_overwrite)")
    if not job.valid_rows:
        raise TransferError(422, "No valid rows to import")
    job.mode, job.status, job.confirmed_by, job.confirmed_at = mode, ImportStatus.QUEUED, user.id, utcnow()
    outbox.enqueue_unique(db, job.org_id, TOPIC_IMPORT, f"import:{job.id}", {"import_id": job.id})
    audit.record(db, user, user.org_id, "catalog.import_confirmed", "product_import", job.id, data={"mode": mode, "overwrite": allow_overwrite})
    return job


def cancel(db: Session, user: User, import_id: int) -> ProductImport:
    job = catalog.owned(db, ProductImport, import_id, user.org_id, "Import", lock=True)
    if job.status != ImportStatus.VALIDATED:
        raise TransferError(409, "Only imports awaiting confirmation can be cancelled")
    job.status = ImportStatus.CANCELLED
    return job


# --- processing (outbox worker) ----------------------------------------------------------------------------------------

def handle_import_event(db: Session, org_id: int, payload: dict) -> None:
    job = db.scalar(select(ProductImport).where(ProductImport.id == payload["import_id"]).with_for_update(skip_locked=True))
    if job is None or job.status not in (ImportStatus.QUEUED, ImportStatus.RUNNING):
        return
    user = db.get(User, job.confirmed_by)
    job.status = ImportStatus.RUNNING
    created = updated = skipped = 0
    failed: list[dict] = []
    products: dict[tuple, Product] = {}
    for r in job.rows:
        if not r["valid"]:
            skipped += 1
            continue
        try:
            with db.begin_nested():
                sku = db.scalar(select(Sku).where(Sku.org_id == job.org_id, Sku.code == r["sku_code"]).with_for_update())
                if sku is None:
                    if job.mode == "update":
                        raise TransferError(409, "SKU does not exist (update mode)")
                    key = (r["category_id"], r["product_name"].lower())
                    prod = products.get(key) or db.scalar(select(Product).where(
                        Product.org_id == job.org_id, Product.category_id == r["category_id"], func.lower(Product.name) == key[1]).limit(1))
                    if prod is None:
                        prod = Product(org_id=job.org_id, category_id=r["category_id"], name=r["product_name"], description=r["description"],
                                       tax_rate_pct=Decimal(r["tax_rate_pct"] or 0), status=ProductStatus(r["status"]))
                        db.add(prod)
                        db.flush()
                    products[key] = prod
                    sku = Sku(org_id=job.org_id, product_id=prod.id, code=r["sku_code"], barcode=r["barcode"], attributes=r["attributes"],
                              price=Decimal(r["price"]), weight_kg=Decimal(r["weight_kg"]) if r["weight_kg"] else None,
                              volume_m3=Decimal(r["volume_m3"]) if r["volume_m3"] else None, units_per_pallet=r["units_per_pallet"])
                    db.add(sku)
                    db.flush()
                    catalog.record_initial_price(db, user, sku, source="import")
                    created += 1
                else:
                    if job.mode == "create":
                        raise TransferError(409, "SKU already exists (create mode never overwrites)")
                    prod = db.scalar(select(Product).where(Product.id == sku.product_id).with_for_update())
                    prod.name, prod.category_id = r["product_name"], r["category_id"]
                    if r["description"] is not None:
                        prod.description = r["description"]
                    if r["tax_rate_pct"] is not None:
                        prod.tax_rate_pct = Decimal(r["tax_rate_pct"])
                    prod.status = ProductStatus(r["status"])
                    sku.barcode, sku.attributes = r["barcode"], r["attributes"] or sku.attributes
                    for f in ("weight_kg", "volume_m3"):
                        if r[f]:
                            setattr(sku, f, Decimal(r[f]))
                    if r["units_per_pallet"]:
                        sku.units_per_pallet = r["units_per_pallet"]
                    if Decimal(r["price"]) != sku.price:
                        catalog.change_price(db, user, sku.id, Decimal(r["price"]), r["currency"], f"Import #{job.id}", source="import")
                    db.flush()
                    updated += 1
        except TransferError as e:
            failed.append({"row": r["row"], "sku_code": r["sku_code"], "message": str(e.detail)})
        except IntegrityError:
            failed.append({"row": r["row"], "sku_code": r["sku_code"], "message": "Conflicts with an existing SKU code or barcode"})
    job.status, job.finished_at = ImportStatus.DONE, utcnow()
    job.result = {**(job.result or {}), "created": created, "updated": updated, "skipped_invalid": skipped, "failed": failed[:ERRORS_KEPT]}
    audit.record(db, user, job.org_id, "catalog.import_done", "product_import", job.id,
                 data={"created": created, "updated": updated, "failed": len(failed)})
