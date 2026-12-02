# Copyright 2026 Altixia LLC
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Read an AICPA Audit Data Standards package and apply the validation tests.

This module reads only the files of the package, never the database, so that a
mistake of the code that wrote them is caught. It has no dependency on Odoo.

Interface (also used by the import module):

- ``read_package(source)`` reads a zip (path, bytes or binary file object) or a
  directory, and returns a :class:`Package`. The supporting documents are not
  loaded: each one is a :class:`Document`, read from the zip or the directory
  only when needed;
- ``validate(package, strict=True)`` applies the tests of section 1.5 of the
  standard and returns a :class:`ValidationResult` with the anomalies and the
  control totals of each slice. ``strict`` also requires the exact header of
  the files written by this module (all the columns, in the order of the
  standard); without it, only the level 1 fields are required, in any order.
"""

import contextlib
import hashlib
import io
import os
import re
import zipfile
from collections import defaultdict, namedtuple
from datetime import date
from decimal import Decimal, InvalidOperation

from . import ads_format as fmt

Anomaly = namedtuple("Anomaly", ["test", "slice", "ref", "message"])

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
AMOUNT_RE = re.compile(r"^-?\d+(\.\d+)?$")
GL_NAME_RE = re.compile(r"^GL_Detail_(\d{8})_(\d{8})\.txt$")
TB_NAME_RE = re.compile(r"^Trial_Balance_(\d{8})_(\d{8})\.txt$")
# Only CR and LF end a row; str.splitlines() would also cut a value at U+2028,
# U+0085, a form feed and a few other characters.
LINE_BREAK_RE = re.compile(r"\r\n|\r|\n")
CHUNK_SIZE = 1024 * 1024


class Table:
    """One pipe-delimited file: its header and its rows as dicts."""

    def __init__(self, name, header, rows):
        self.name = name
        self.header = header
        self.rows = rows


class Document:
    """A supporting document of a package, read from the zip or the directory
    only when needed, so that a package never holds all its documents."""

    def __init__(self, source, name, size):
        self.source = source
        self.name = name
        self.size = size

    @contextlib.contextmanager
    def open(self):
        """Give a binary file object on the document, closed after use."""
        if isinstance(self.source, str | os.PathLike) and os.path.isdir(self.source):
            with open(os.path.join(self.source, self.name), "rb") as handle:
                yield handle
            return
        with (
            zipfile.ZipFile(_zip_source(self.source)) as archive,
            archive.open(self.name) as handle,
        ):
            yield handle

    def read_bytes(self):
        with self.open() as handle:
            return handle.read()

    def sha256(self):
        digest = hashlib.sha256()
        with self.open() as handle:
            for chunk in iter(lambda: handle.read(CHUNK_SIZE), b""):
                digest.update(chunk)
        return digest.hexdigest()


def _zip_source(source):
    if isinstance(source, bytes | bytearray):
        return io.BytesIO(source)
    if hasattr(source, "seek"):
        source.seek(0)
    return source


class Slice:
    """A GL_Detail file and the Trial_Balance file of the same dates."""

    def __init__(self, key, date_from, date_to, gl, tb):
        self.key = key
        self.date_from = date_from
        self.date_to = date_to
        self.gl = gl
        self.tb = tb

    @property
    def label(self):
        return f"{self.date_from:%Y-%m-%d}..{self.date_to:%Y-%m-%d}"


class Package:
    def __init__(self):
        self.slices = []
        self.chart = None
        self.sources = None
        self.documents_listing = None
        self.documents = {}
        self.files = {}
        self.anomalies = []

    @property
    def business_units(self):
        codes = set()
        tables = (
            [self.chart] + [s.gl for s in self.slices] + [s.tb for s in self.slices]
        )
        for table in tables:
            if table and "Business_Unit_Code" in table.header:
                codes.update(row.get("Business_Unit_Code", "") for row in table.rows)
        return codes


class SliceTotals:
    def __init__(self):
        self.entries = 0
        self.lines = 0
        self.debit = Decimal(0)
        self.credit = Decimal(0)
        self.revenue = Decimal(0)
        self.expenses = Decimal(0)

    @property
    def result(self):
        return self.revenue - self.expenses


class ValidationResult:
    def __init__(self, anomalies, totals):
        self.anomalies = anomalies
        self.totals = totals

    @property
    def ok(self):
        return not self.anomalies


def _parse_table(name, data, anomalies):
    try:
        text = data.decode(fmt.ENCODING)
    except UnicodeDecodeError:
        anomalies.append(Anomaly("encoding", "", name, "The file is not UTF-8."))
        return Table(name, [], [])
    if text.startswith("\ufeff"):
        text = text[1:]
    lines = LINE_BREAK_RE.split(text)
    if not lines[0]:
        anomalies.append(Anomaly("header", "", name, "The file is empty."))
        return Table(name, [], [])
    header = lines[0].split(fmt.DELIMITER)
    rows = []
    for number, line in enumerate(lines[1:], start=2):
        if not line:
            continue
        values = line.split(fmt.DELIMITER)
        if len(values) != len(header):
            anomalies.append(
                Anomaly(
                    "format",
                    "",
                    f"{name}:{number}",
                    f"{len(values)} values for {len(header)} columns.",
                )
            )
            continue
        rows.append(dict(zip(header, values, strict=True)))
    return Table(name, header, rows)


def _parse_date8(text):
    return date(int(text[:4]), int(text[4:6]), int(text[6:8]))


def _is_document(path):
    return path.startswith(fmt.SUPPORTING_DOCUMENTS_DIR + "/")


def _load_files(source):
    """Return a dict {relative path: bytes} for a zip or a directory; the
    supporting documents are given as :class:`Document`, not read."""
    files = {}
    if isinstance(source, str | os.PathLike) and os.path.isdir(source):
        for root, _dirs, names in os.walk(source):
            for file_name in names:
                path = os.path.join(root, file_name)
                relative = os.path.relpath(path, source).replace(os.sep, "/")
                if _is_document(relative):
                    files[relative] = Document(source, relative, os.path.getsize(path))
                    continue
                with open(path, "rb") as handle:
                    files[relative] = handle.read()
        return files
    with zipfile.ZipFile(_zip_source(source)) as archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            if _is_document(info.filename):
                files[info.filename] = Document(source, info.filename, info.file_size)
            else:
                files[info.filename] = archive.read(info)
    return files


def read_package(source):
    """Read a package from a zip (path, bytes, file object) or a directory."""
    package = Package()
    anomalies = package.anomalies
    package.files = files = _load_files(source)
    gl_files, tb_files = {}, {}
    for path in files:
        if "/" in path:
            continue
        match = GL_NAME_RE.match(path)
        if match:
            gl_files[match.groups()] = path
        match = TB_NAME_RE.match(path)
        if match:
            tb_files[match.groups()] = path
    if not gl_files:
        anomalies.append(Anomaly("files", "", "GL_Detail", "No GL_Detail file."))
    for key in sorted(set(gl_files) | set(tb_files)):
        if key not in tb_files:
            anomalies.append(
                Anomaly(
                    "files", "", gl_files[key], "No Trial_Balance for this GL_Detail."
                )
            )
            continue
        if key not in gl_files:
            anomalies.append(
                Anomaly(
                    "files", "", tb_files[key], "No GL_Detail for this Trial_Balance."
                )
            )
            continue
        try:
            date_from, date_to = _parse_date8(key[0]), _parse_date8(key[1])
        except ValueError:
            anomalies.append(
                Anomaly("files", "", gl_files[key], "Invalid dates in the file name.")
            )
            continue
        package.slices.append(
            Slice(
                key,
                date_from,
                date_to,
                _parse_table(gl_files[key], files[gl_files[key]], anomalies),
                _parse_table(tb_files[key], files[tb_files[key]], anomalies),
            )
        )
    for attr, file_name in (
        ("chart", fmt.CHART_OF_ACCOUNTS_FILE),
        ("sources", fmt.SOURCE_LISTING_FILE),
    ):
        if file_name in files:
            setattr(package, attr, _parse_table(file_name, files[file_name], anomalies))
        else:
            anomalies.append(Anomaly("files", "", file_name, "The file is missing."))
    listing = fmt.SUPPORTING_DOCUMENTS_LISTING_FILE
    if listing in files:
        package.documents_listing = _parse_table(listing, files[listing], anomalies)
    prefix = fmt.SUPPORTING_DOCUMENTS_DIR + "/"
    package.documents = {
        path[len(prefix) :]: document
        for path, document in files.items()
        if _is_document(path)
    }
    return package


def _check_header(table, expected, level1, strict, anomalies, slice_label=""):
    if strict:
        if table.header != expected:
            anomalies.append(
                Anomaly(
                    "header",
                    slice_label,
                    table.name,
                    "The columns are not those of the standard, in its order.",
                )
            )
        return
    missing = [field for field in level1 if field not in table.header]
    if missing:
        anomalies.append(
            Anomaly(
                "header",
                slice_label,
                table.name,
                "Missing level 1 fields: {}.".format(", ".join(missing)),
            )
        )


def _decimal(text):
    if not AMOUNT_RE.match(text or ""):
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def _valid_date(text):
    if not DATE_RE.match(text or ""):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _check_required(table, level1, anomalies, slice_label, ref_field):
    present = [field for field in level1 if field in table.header]
    for row in table.rows:
        empty = [f for f in present if f not in fmt.MAY_BE_EMPTY and not row.get(f)]
        if empty:
            anomalies.append(
                Anomaly(
                    "required",
                    slice_label,
                    row.get(ref_field, table.name),
                    "Empty level 1 fields: {}.".format(", ".join(empty)),
                )
            )


def _check_chart(chart, anomalies):
    """Return {account code: Account_Type}."""
    account_types = {}
    for row in chart.rows:
        code = row.get("GL_Account_Number", "")
        if code in account_types:
            anomalies.append(Anomaly("chart", "", code, "Account listed twice."))
        account_types[code] = row.get("Account_Type", "")
        if row.get("Account_Type") not in fmt.ACCOUNT_TYPES:
            message = "Unknown Account_Type {!r}.".format(row.get("Account_Type"))
            anomalies.append(Anomaly("chart", "", code, message))
    return account_types


def _check_gl_row(row, piece, header, anomalies):
    """Check the form of one GL_Detail row; return its signed amount or None."""
    label, ref = piece.label, row.get("Journal_ID", "")
    amount = _decimal(row.get("Amount", ""))
    indicator = row.get("Amount_Credit_Debit_Indicator", "")
    if amount is None or amount < 0:
        message = "Invalid Amount {!r}.".format(row.get("Amount"))
        anomalies.append(Anomaly("amount", label, ref, message))
        return None
    if indicator not in ("D", "C"):
        message = f"Invalid debit/credit indicator {indicator!r}."
        anomalies.append(Anomaly("amount", label, ref, message))
        return None
    effective = _valid_date(row.get("Effective_Date", ""))
    if effective is None:
        message = "Invalid Effective_Date {!r}.".format(row.get("Effective_Date"))
        anomalies.append(Anomaly("date", label, ref, message))
    elif not piece.date_from <= effective <= piece.date_to:
        message = f"Effective_Date {effective} outside the file dates."
        anomalies.append(Anomaly("date", label, ref, message))
    if "Entered_Date" in header and _valid_date(row.get("Entered_Date", "")) is None:
        message = "Invalid Entered_Date {!r}.".format(row.get("Entered_Date"))
        anomalies.append(Anomaly("date", label, ref, message))
    if len(row.get("Amount_Currency", "")) != 3:
        anomalies.append(Anomaly("currency", label, ref, "Invalid Amount_Currency."))
    local = row.get("Local_Amount", "")
    if local and _decimal(local) is None:
        message = f"Invalid Local_Amount {local!r}."
        anomalies.append(Anomaly("amount", label, ref, message))
    if row.get("Reversal_Indicator", "") not in ("", "1", "2"):
        message = "Invalid Reversal_Indicator."
        anomalies.append(Anomaly("reversal", label, ref, message))
    return amount if indicator == "D" else -amount


def _check_gl(piece, account_types, source_codes, anomalies):
    """Check GL_Detail; return its totals and the movements by account."""
    label, gl = piece.label, piece.gl
    totals = SliceTotals()
    by_entry, by_source = defaultdict(Decimal), defaultdict(Decimal)
    by_account = defaultdict(Decimal)
    for row in gl.rows:
        signed = _check_gl_row(row, piece, gl.header, anomalies)
        if signed is None:
            continue
        ref = row.get("Journal_ID", "")
        account = row.get("GL_Account_Number", "")
        source = row.get("Source", "")
        by_entry[ref] += signed
        by_source[source] += signed
        by_account[account] += signed
        if signed >= 0:
            totals.debit += signed
        else:
            totals.credit -= signed
        if account not in account_types:
            message = f"Account {account} not in the chart."
            anomalies.append(Anomaly("account", label, ref, message))
        if source not in source_codes:
            message = f"Source {source} not in Source_Listing."
            anomalies.append(Anomaly("source", label, ref, message))
    totals.entries = len(by_entry)
    totals.lines = len(gl.rows)
    for test_ref, balances in (("entry", by_entry), ("source", by_source)):
        for ref, balance in sorted(balances.items()):
            if balance:
                what = test_ref.capitalize()
                message = f"{what} not balanced (difference {balance})."
                anomalies.append(Anomaly("balance", label, ref, message))
    if totals.debit != totals.credit:
        message = f"Debits {totals.debit} differ from credits {totals.credit}."
        anomalies.append(Anomaly("balance", label, gl.name, message))
    for account, movement in by_account.items():
        if account_types.get(account) == "Revenue":
            totals.revenue -= movement
        elif account_types.get(account) == "Expenses":
            totals.expenses += movement
    return totals, by_entry, by_account


def _check_trial_balance(piece, account_types, by_account, anomalies):
    label, tb = piece.label, piece.tb
    balances = {}
    sum_beginning = sum_ending = Decimal(0)
    for row in tb.rows:
        account = row.get("GL_Account_Number", "")
        beginning = _decimal(row.get("Amount_Beginning", ""))
        ending = _decimal(row.get("Amount_Ending", ""))
        if beginning is None or ending is None:
            anomalies.append(
                Anomaly("amount", label, account, "Invalid balance amount.")
            )
            continue
        if _valid_date(row.get("Balance_AsOf_Date", "")) is None:
            message = "Invalid Balance_AsOf_Date."
            anomalies.append(Anomaly("date", label, account, message))
        if account in balances:
            message = "Account listed twice."
            anomalies.append(Anomaly("trial_balance", label, account, message))
        balances[account] = (beginning, ending)
        sum_beginning += beginning
        sum_ending += ending
        if account not in account_types:
            message = f"Account {account} not in the chart."
            anomalies.append(Anomaly("account", label, account, message))
        movement = by_account.get(account, Decimal(0))
        if beginning + movement != ending:
            message = (
                f"Beginning {beginning} + movements {movement} != ending {ending}."
            )
            anomalies.append(Anomaly("roll_forward", label, account, message))
    for account in sorted(set(by_account) - set(balances)):
        message = "Account of GL_Detail not in Trial_Balance."
        anomalies.append(Anomaly("trial_balance", label, account, message))
    if sum_beginning or sum_ending:
        message = (
            f"Balances do not sum to zero (beginning {sum_beginning}, "
            f"ending {sum_ending})."
        )
        anomalies.append(Anomaly("trial_balance", label, tb.name, message))


def _check_documents(package, journal_ids, strict, anomalies):
    listing = package.documents_listing
    if listing is None:
        if package.documents:
            message = "Documents without listing."
            anomalies.append(
                Anomaly("documents", "", fmt.SUPPORTING_DOCUMENTS_DIR, message)
            )
        return
    if strict:
        _check_header(listing, fmt.SUPPORTING_DOCUMENTS_FIELDS, [], True, anomalies)
    listed = set()
    for row in listing.rows:
        file_name = row.get("File_Name", "")
        if file_name in listed:
            anomalies.append(Anomaly("documents", "", file_name, "File listed twice."))
        listed.add(file_name)
        if row.get("Journal_ID") not in journal_ids:
            message = "Linked to an unknown entry {!r}.".format(row.get("Journal_ID"))
            anomalies.append(Anomaly("documents", "", file_name, message))
        document = package.documents.get(file_name)
        if document is None:
            anomalies.append(Anomaly("documents", "", file_name, "File missing."))
        elif document.sha256() != row.get("SHA256"):
            message = "SHA-256 does not match."
            anomalies.append(Anomaly("documents", "", file_name, message))
    for file_name in sorted(set(package.documents) - listed):
        anomalies.append(Anomaly("documents", "", file_name, "File not listed."))


def validate(package, strict=True):
    """Apply the validation tests of section 1.5 of the standard."""
    anomalies = list(package.anomalies)
    totals = {}
    chart = package.chart or Table("", [], [])
    sources = package.sources or Table("", [], [])
    if package.chart is not None:
        _check_header(
            chart,
            fmt.CHART_OF_ACCOUNTS_FIELDS,
            fmt.CHART_OF_ACCOUNTS_LEVEL1,
            strict,
            anomalies,
        )
    if package.sources is not None:
        _check_header(
            sources,
            fmt.SOURCE_LISTING_FIELDS,
            fmt.SOURCE_LISTING_LEVEL1,
            strict,
            anomalies,
        )
    _check_required(
        chart, fmt.CHART_OF_ACCOUNTS_LEVEL1, anomalies, "", "GL_Account_Number"
    )
    _check_required(sources, fmt.SOURCE_LISTING_LEVEL1, anomalies, "", "Source")
    account_types = _check_chart(chart, anomalies)
    source_codes = {row.get("Source", "") for row in sources.rows}
    journal_ids = set()
    for piece in package.slices:
        label = piece.label
        _check_header(
            piece.gl,
            fmt.GL_DETAIL_FIELDS,
            fmt.GL_DETAIL_LEVEL1,
            strict,
            anomalies,
            label,
        )
        _check_header(
            piece.tb,
            fmt.TRIAL_BALANCE_FIELDS,
            fmt.TRIAL_BALANCE_LEVEL1,
            strict,
            anomalies,
            label,
        )
        _check_required(piece.gl, fmt.GL_DETAIL_LEVEL1, anomalies, label, "Journal_ID")
        _check_required(
            piece.tb, fmt.TRIAL_BALANCE_LEVEL1, anomalies, label, "GL_Account_Number"
        )
        slice_totals, by_entry, by_account = _check_gl(
            piece, account_types, source_codes, anomalies
        )
        totals[piece.key] = slice_totals
        journal_ids |= set(by_entry)
        _check_trial_balance(piece, account_types, by_account, anomalies)
    _check_documents(package, journal_ids, strict, anomalies)
    return ValidationResult(anomalies, totals)
