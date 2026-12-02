# Copyright 2026 Altixia LLC
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Read the posted entries of one company and write the files of the package.

Read only: nothing is written in the database, and nothing is read with
superuser rights, so that what the user cannot read is not exported.
"""

import hashlib
import os
import re
import shutil
import unicodedata
import zipfile
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from odoo.tools import split_every

from . import ads_format as fmt

BATCH_SIZE = 5000
# File systems limit a file name to 255 bytes; keep a margin.
DOCUMENT_NAME_BYTES = 200
DOCUMENT_EXTENSION_BYTES = 16
DOCUMENT_COUNTER_BYTES = 8
FORMAT_VERSION = "1.0"

ACCOUNT_TYPE_MAP = {
    "asset_receivable": "Assets",
    "asset_cash": "Assets",
    "asset_current": "Assets",
    "asset_non_current": "Assets",
    "asset_prepayments": "Assets",
    "asset_fixed": "Assets",
    "liability_payable": "Liabilities",
    "liability_credit_card": "Liabilities",
    "liability_current": "Liabilities",
    "liability_non_current": "Liabilities",
    "equity": "Equity",
    "equity_unaffected": "Equity",
    "income": "Revenue",
    "income_other": "Revenue",
    "expense": "Expenses",
    "expense_depreciation": "Expenses",
    "expense_direct_cost": "Expenses",
}
PROFIT_AND_LOSS_TYPES = [
    t for t, kind in ACCOUNT_TYPE_MAP.items() if kind in ("Revenue", "Expenses")
]
JOURNAL_TYPE_MAP = {
    "sale": "Sales",
    "purchase": "Purchase",
    "bank": "Bank",
    "cash": "Cash",
    "credit": "Credit Card",
    "general": "Miscellaneous",
}
EMPTY_LEVEL2 = {
    "GL_Detail": [
        "Entered_Time",
        "Approved_By",
        "Approved_Date",
        "Last_Modified_By",
        "Last_Modified_Date",
        "Reporting_Amount",
        "Reporting_Amount_Currency",
        *fmt.SEGMENTS,
    ],
    "Trial_Balance": [
        "Amount_Beginning_Reporting",
        "Amount_Beginning_Local",
        "Amount_Reporting_Currency",
        "Amount_Local_Currency",
        "Amount_Ending_Reporting",
        "Amount_Ending_Local",
        *fmt.SEGMENTS,
    ],
    "Chart_Of_Accounts": [
        "GL_Account_Description",
        "Parent_GL_Account_Number",
        *fmt.SEGMENTS,
    ],
    "Source_Listing": [
        "System_Manual_Identifier",
        "Business_Process_Major",
        "Business_Process_Minor",
    ],
}
ADDED_COLUMNS_TEXT = [
    (
        "Counterparty_ID",
        "identifier of the customer or vendor of the line (the company, not the "
        "contact person) in the source books; the same on all its lines and from "
        "one package to the next, and different for two counterparties with the "
        "same name; empty when the line has no counterparty.",
    ),
    (
        "Counterparty_Name",
        "name of that customer or vendor; empty when the line has no counterparty. "
        "The name is also appended to JE_Line_Description, for a reader that "
        "ignores the two added columns.",
    ),
]

LINE_FIELDS = [
    "move_id",
    "account_id",
    "name",
    "debit",
    "credit",
    "currency_id",
    "amount_currency",
    "partner_id",
    "journal_id",
    "date",
]
MOVE_FIELDS = [
    "name",
    "ref",
    "date",
    "journal_id",
    "create_uid",
    "create_date",
    "reversed_entry_id",
    "reversal_move_ids",
    "state",
]


class AdsError(Exception):
    """A condition that prevents writing a correct package.

    ``code`` names the condition, so that the caller can show a translated
    message: ``dates`` (start after end), ``no_unaffected_account`` (results of
    previous fiscal years to carry forward, but no account to receive them).
    """

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class SliceInfo:
    """The part of the requested period that lies in one fiscal year."""

    def __init__(self, date_from, date_to, fiscal_year_start, fiscal_year_end, locked):
        self.date_from = date_from
        self.date_to = date_to
        self.fiscal_year_start = fiscal_year_start
        self.fiscal_year_end = fiscal_year_end
        self.locked = locked

    @property
    def key(self):
        return (f"{self.date_from:%Y%m%d}", f"{self.date_to:%Y%m%d}")

    @property
    def fiscal_year(self):
        return str(self.fiscal_year_end.year)

    @property
    def gl_file_name(self):
        return fmt.gl_detail_file_name(self.date_from, self.date_to)

    @property
    def tb_file_name(self):
        return fmt.trial_balance_file_name(self.date_from, self.date_to)

    def period(self, day):
        """``M<n>``: rank of the month of ``day`` in the fiscal year."""
        start = self.fiscal_year_start
        rank = (day.year - start.year) * 12 + day.month - start.month + 1
        if day.day < start.day:
            rank -= 1
        return f"M{rank}"


class Counters:
    def __init__(self):
        self.off_balance_lines = 0
        self.unique_journal_ids = 0
        self.reversed_and_reversal = 0
        self.several_reversals = 0
        self.documents = 0
        self.documents_size = 0


def fit_bytes(text, size):
    """Cut ``text`` so that it takes at most ``size`` bytes in UTF-8."""
    encoded = text.encode()
    if len(encoded) <= size:
        return text
    return encoded[:size].decode("utf-8", "ignore").rstrip()


def safe_company_name(name):
    ascii_name = (
        unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()
    )
    return re.sub(r"[^A-Za-z0-9-]+", "-", ascii_name).strip("-") or "company"


def package_file_name(company, date_from, date_to):
    return (
        f"ADS_{safe_company_name(company.name)}_{date_from:%Y%m%d}_{date_to:%Y%m%d}.zip"
    )


def human_size(size):
    value = float(size)
    for unit in ("bytes", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "bytes" else f"{value:.1f} {unit}"
        value /= 1024


class AdsBuilder:
    """Build the package of one company for one period."""

    def __init__(self, env, company, date_from, date_to, include_attachments=True):
        if date_from > date_to:
            raise AdsError("dates", "The start date is after the end date.")
        context = dict(env.context, lang="en_US", active_test=False)
        self.env = env(context=context)["res.company"].with_company(company).env
        self.company = company.with_env(self.env)
        self.date_from = date_from
        self.date_to = date_to
        self.include_attachments = include_attachments
        self.currency = self.company.currency_id
        self.digits = self.currency.decimal_places
        self.cleaner = fmt.TextCleaner()
        self.counters = Counters()
        self.entered_by = {}
        self.slices = self._compute_slices()
        self.business_unit = self.cleaner.clean(self.company.name, "Business_Unit_Code")
        self._journal_id_cache = {}
        self._made_unique = set()
        self._used_journal_ids = set()
        self._duplicate_names = None
        self._journal_codes = None

    # ------------------------------------------------------------------
    # Slices and domains
    # ------------------------------------------------------------------

    def _compute_slices(self):
        locks = [
            d
            for d in (self.company.fiscalyear_lock_date, self.company.hard_lock_date)
            if d
        ]
        lock = max(locks) if locks else None
        slices = []
        current = self.date_from
        while current <= self.date_to:
            fiscal_year = self.company.compute_fiscalyear_dates(current)
            end = min(fiscal_year["date_to"], self.date_to)
            slices.append(
                SliceInfo(
                    current,
                    end,
                    fiscal_year["date_from"],
                    fiscal_year["date_to"],
                    bool(lock and end <= lock),
                )
            )
            current = end + timedelta(days=1)
        return slices

    def _base_domain(self):
        return [
            ("company_id", "=", self.company.id),
            ("parent_state", "=", "posted"),
            ("display_type", "not in", ("line_section", "line_note")),
        ]

    def _line_domain(self, date_from=None, date_to=None, before=None):
        domain = self._base_domain() + [
            ("account_id.account_type", "!=", "off_balance")
        ]
        if date_from:
            domain.append(("date", ">=", date_from))
        if date_to:
            domain.append(("date", "<=", date_to))
        if before:
            domain.append(("date", "<", before))
        return domain

    # ------------------------------------------------------------------
    # Check step
    # ------------------------------------------------------------------

    def check(self):
        """Count entries, lines and documents of the period, without writing."""
        lines = self.env["account.move.line"]
        domain = self._line_domain(self.date_from, self.date_to)
        groups = lines._read_group(domain, ["move_id"])
        moves = self.env["account.move"].browse(sorted(move.id for (move,) in groups))
        attachments = self._find_attachments(moves) if self.include_attachments else []
        return {
            "entry_count": len(moves),
            "line_count": lines.search_count(domain),
            "attachment_count": len(attachments),
            "attachment_size": sum(att.file_size or 0 for _move, att in attachments),
            "attachment_largest": max(
                (att.file_size or 0 for _move, att in attachments), default=0
            ),
        }

    # ------------------------------------------------------------------
    # Journal_ID
    # ------------------------------------------------------------------

    def _journal_code(self, journal_id):
        if self._journal_codes is None:
            journals = self.env["account.journal"].search([])
            self._journal_codes = {j.id: j.code for j in journals}
        if journal_id not in self._journal_codes:
            self._journal_codes[journal_id] = (
                self.env["account.journal"].browse(journal_id).code
            )
        return self._journal_codes[journal_id]

    def _names_in_several_journals(self):
        if self._duplicate_names is None:
            groups = self.env["account.move"]._read_group(
                [("company_id", "=", self.company.id), ("state", "=", "posted")],
                ["name"],
                ["journal_id:count_distinct"],
                having=[("journal_id:count_distinct", ">", 1)],
            )
            self._duplicate_names = {name for name, _count in groups}
        return self._duplicate_names

    def journal_id(self, move):
        """Number of the entry, unique in the package.

        The number of the entry when it fits as is. A number used in several
        journals gets the code of the journal. A number that had to be cleaned
        or cut gets the record number too, as cleaning or cutting may make two
        numbers equal. The additions fit within the length of the field, and a
        number already given to another entry gets a counter until it is free.
        """
        if move.id not in self._journal_id_cache:
            clean = self.cleaner.clean
            raw = move.name or f"ID{move.id}"
            suffix = ""
            if raw in self._names_in_several_journals():
                suffix = f" [{clean(self._journal_code(move.journal_id.id), None)}]"
            base = clean(raw, None)
            limit = fmt.MAX_LENGTH["Journal_ID"]
            if base != raw or len(base) + len(suffix) > limit:
                suffix += f" #{move.id}"
            if len(base) + len(suffix) > limit:
                self.cleaner.truncated += 1
            journal_id = self._fit(base, suffix, limit)
            counter = 1
            while journal_id in self._used_journal_ids:
                counter += 1
                journal_id = self._fit(base, f"{suffix} #{move.id}-{counter}", limit)
            if journal_id != raw:
                self._made_unique.add(move.id)
            self._used_journal_ids.add(journal_id)
            self._journal_id_cache[move.id] = journal_id
        return self._journal_id_cache[move.id]

    @staticmethod
    def _fit(base, suffix, limit):
        if len(base) + len(suffix) > limit:
            base = base[: max(limit - len(suffix), 0)].rstrip()
        return (base + suffix)[:limit]

    # ------------------------------------------------------------------
    # GL_Detail
    # ------------------------------------------------------------------

    def _entered_by(self, user):
        if not user:
            return "UNKNOWN"
        login = user.login or ""
        value = (
            login
            if 0 < len(login) <= 25 and fmt.DELIMITER not in login
            else f"U{user.id}"
        )
        self.entered_by.setdefault(value, user.name or "")
        return value

    def _move_header(self, move, first_line):
        clean = self.cleaner.clean
        reversals = move.reversal_move_ids.filtered(lambda m: m.state == "posted")
        indicator, reversal_id = "", ""
        if reversals:
            indicator = "1"
            first = min(reversals, key=lambda m: (m.date, m.name or "", m.id))
            reversal_id = self.journal_id(first)
            if move.reversed_entry_id:
                self.counters.reversed_and_reversal += 1
            if len(reversals) > 1:
                self.counters.several_reversals += 1
        elif move.reversed_entry_id:
            indicator = "2"
        journal_id = self.journal_id(move)
        if move.id in self._made_unique:
            self.counters.unique_journal_ids += 1
        description = move.ref or first_line.name or move.journal_id.name
        return {
            "Journal_ID": journal_id,
            "JE_Header_Description": clean(description, "JE_Header_Description"),
            "Source": clean(move.journal_id.code, "Source"),
            "Entered_By": self._entered_by(move.create_uid),
            "Entered_Date": fmt.format_date(
                move.create_date and move.create_date.date()
            ),
            "Reversal_Indicator": indicator,
            "Reversal_Journal_ID": reversal_id,
        }

    def _gl_rows(self, piece, move_order):
        clean = self.cleaner.clean
        lines_model = self.env["account.move.line"]
        ids = lines_model.search(
            self._line_domain(piece.date_from, piece.date_to),
            order="date, move_name, move_id, id",
        ).ids
        current_move, header, number = None, None, 0
        for batch in split_every(BATCH_SIZE, ids):
            lines = lines_model.browse(batch)
            lines.fetch(LINE_FIELDS)
            lines.move_id.fetch(MOVE_FIELDS)
            for line in lines:
                move = line.move_id
                if move.id != current_move:
                    current_move, number = move.id, 0
                    header = self._move_header(move, line)
                    move_order.append(move.id)
                number += 1
                debit, credit = line.debit, line.credit
                is_debit = debit > 0 or not credit
                partner = line.partner_id.commercial_partner_id
                description = line.name or line.account_id.name or ""
                if partner:
                    description = f"{description} — {partner.name or ''}"
                row = dict(header)
                row.update(
                    {
                        "Journal_ID_Line_Number": str(number),
                        "JE_Line_Description": clean(
                            description, "JE_Line_Description"
                        ),
                        "Business_Unit_Code": self.business_unit,
                        "Effective_Date": fmt.format_date(line.date),
                        "Fiscal_Year": piece.fiscal_year,
                        "Period": piece.period(line.date),
                        "GL_Account_Number": clean(
                            line.account_id.code, "GL_Account_Number"
                        ),
                        "Amount": fmt.format_amount(
                            debit if is_debit else credit, self.digits
                        ),
                        "Amount_Credit_Debit_Indicator": "D" if is_debit else "C",
                        "Amount_Currency": self.currency.name,
                    }
                )
                currency = line.currency_id
                if currency and currency != self.currency:
                    local = line.amount_currency if is_debit else -line.amount_currency
                    row["Local_Amount"] = fmt.format_amount(
                        local, currency.decimal_places
                    )
                    row["Local_Amount_Currency"] = currency.name
                if partner:
                    row["Counterparty_ID"] = str(partner.id)
                    row["Counterparty_Name"] = clean(partner.name, "Counterparty_Name")
                yield row
            self.env.invalidate_all()

    # ------------------------------------------------------------------
    # Trial_Balance
    # ------------------------------------------------------------------

    def _sum_by_account(self, domain):
        groups = self.env["account.move.line"]._read_group(
            domain, ["account_id"], ["balance:sum", "__count"]
        )
        return {
            account.id: (fmt.to_decimal(total, self.digits), count)
            for account, total, count in groups
        }

    def _unaffected_earnings_account(self):
        accounts = self.env["account.account"]
        return accounts.search(
            [
                *accounts._check_company_domain(self.company),
                ("account_type", "=", "equity_unaffected"),
            ],
            limit=1,
        )

    def _tb_rows(self, piece):
        base = self._line_domain()
        balance_sheet = [("account_id.account_type", "not in", PROFIT_AND_LOSS_TYPES)]
        profit_loss = [("account_id.account_type", "in", PROFIT_AND_LOSS_TYPES)]
        opening = defaultdict(Decimal)
        for account_id, (total, _count) in self._sum_by_account(
            base + balance_sheet + [("date", "<", piece.date_from)]
        ).items():
            opening[account_id] += total
        for account_id, (total, _count) in self._sum_by_account(
            base
            + profit_loss
            + [("date", ">=", piece.fiscal_year_start), ("date", "<", piece.date_from)]
        ).items():
            opening[account_id] += total
        prior_results = sum(
            (
                total
                for total, _count in self._sum_by_account(
                    base + profit_loss + [("date", "<", piece.fiscal_year_start)]
                ).values()
            ),
            Decimal(0),
        )
        if prior_results:
            unaffected = self._unaffected_earnings_account()
            if not unaffected:
                raise AdsError(
                    "no_unaffected_account",
                    "The company has no account of type 'Current Year Earnings', "
                    "needed to carry forward the results of previous fiscal years.",
                )
            opening[unaffected.id] += prior_results
        movements = self._sum_by_account(
            self._line_domain(piece.date_from, piece.date_to)
        )
        account_ids = set(movements) | {a for a, value in opening.items() if value}
        accounts = self.env["account.account"].browse(account_ids)
        rows = []
        for account in sorted(accounts, key=lambda a: (a.code or "", a.id)):
            beginning = opening.get(account.id, Decimal(0))
            ending = beginning + movements.get(account.id, (Decimal(0), 0))[0]
            rows.append(
                {
                    "GL_Account_Number": self.cleaner.clean(
                        account.code, "GL_Account_Number"
                    ),
                    "Business_Unit_Code": self.business_unit,
                    "Balance_AsOf_Date": fmt.format_date(piece.date_to),
                    "Fiscal_Year": piece.fiscal_year,
                    "Period": piece.period(piece.date_to),
                    "Amount_Beginning": fmt.format_amount(beginning, self.digits),
                    "Amount_Currency": self.currency.name,
                    "Amount_Ending": fmt.format_amount(ending, self.digits),
                }
            )
        return rows

    # ------------------------------------------------------------------
    # Chart_Of_Accounts and Source_Listing
    # ------------------------------------------------------------------

    def _chart_rows(self):
        accounts = self.env["account.account"]
        captions = dict(
            accounts._fields["account_type"]._description_selection(self.env)
        )
        records = accounts.search(
            [
                *accounts._check_company_domain(self.company),
                ("account_type", "!=", "off_balance"),
            ]
        )
        clean = self.cleaner.clean
        rows = []
        for account in sorted(records, key=lambda a: (a.code or "", a.id)):
            rows.append(
                {
                    "GL_Account_Number": clean(account.code, "GL_Account_Number"),
                    "GL_Account_Name": clean(account.name, "GL_Account_Name"),
                    "Account_Type": ACCOUNT_TYPE_MAP[account.account_type],
                    "Account_Subtype": account.account_type,
                    "FS_Caption": clean(
                        captions.get(account.account_type), "FS_Caption"
                    ),
                    "Business_Unit_Code": self.business_unit,
                }
            )
        return rows

    def _source_rows(self):
        journals = self.env["account.journal"]
        records = journals.search(journals._check_company_domain(self.company))
        clean = self.cleaner.clean
        return [
            {
                "Source": clean(journal.code, "Source"),
                "Source_Description": clean(journal.name, "Source_Description"),
                "ERP_Subledger_Module": JOURNAL_TYPE_MAP.get(
                    journal.type, "Miscellaneous"
                ),
            }
            for journal in sorted(records, key=lambda j: (j.code or "", j.id))
        ]

    # ------------------------------------------------------------------
    # Supporting documents
    # ------------------------------------------------------------------

    def _find_attachments(self, moves):
        """Return [(move, attachment)] for the entries, their payments and
        their bank statement lines, ordered like the entries."""
        if not moves:
            return []
        payments = self.env["account.payment"].search([("move_id", "in", moves.ids)])
        statement_lines = self.env["account.bank.statement.line"].search(
            [("move_id", "in", moves.ids)]
        )
        attachments = self.env["ir.attachment"].search(
            [
                ("type", "=", "binary"),
                "|",
                "|",
                "&",
                ("res_model", "=", "account.move"),
                ("res_id", "in", moves.ids),
                "&",
                ("res_model", "=", "account.payment"),
                ("res_id", "in", payments.ids),
                "&",
                ("res_model", "=", "account.bank.statement.line"),
                ("res_id", "in", statement_lines.ids),
            ],
            order="id",
        )
        owner = {}
        for payment in payments:
            owner[("account.payment", payment.id)] = payment.move_id.id
        for line in statement_lines:
            owner[("account.bank.statement.line", line.id)] = line.move_id.id
        by_move = defaultdict(list)
        for attachment in attachments:
            if attachment.res_model == "account.move":
                move_id = attachment.res_id
            else:
                move_id = owner.get((attachment.res_model, attachment.res_id))
            if move_id:
                by_move[move_id].append(attachment)
        result = []
        for move in moves:
            for attachment in by_move.get(move.id, []):
                result.append((move, attachment))
        return result

    @staticmethod
    def _document_name(journal_id, attachment, used):
        """A file name unique in the folder, that file systems accept: at most
        ``DOCUMENT_NAME_BYTES`` bytes in UTF-8, extension and counter included."""
        prefix = re.sub(r"[^A-Za-z0-9._-]+", "_", journal_id).strip("_") or "entry"
        original = attachment.name or f"attachment-{attachment.id}"
        # control characters, and the separators that some readers take for
        # a line break (U+0085, U+2028, U+2029), never reach the listing
        original = (
            re.sub(
                r'[\\/:*?"<>|\x00-\x1f\x7f-\x9f\u2028\u2029]+', "_", original
            ).strip()
            or "file"
        )
        base, ext = os.path.splitext(f"{prefix}__{original}")
        if len(ext.encode()) > DOCUMENT_EXTENSION_BYTES:
            base, ext = base + ext, ""
        room = DOCUMENT_NAME_BYTES - len(ext.encode()) - DOCUMENT_COUNTER_BYTES
        base = fit_bytes(base, room)
        name, counter = base + ext, 1
        while name.casefold() in used:
            counter += 1
            name = f"{base}-{counter}{ext}"
        used.add(name.casefold())
        return name

    def _write_documents(self, directory, move_order):
        moves = self.env["account.move"].browse(move_order)
        folder = os.path.join(directory, fmt.SUPPORTING_DOCUMENTS_DIR)
        os.makedirs(folder, exist_ok=True)
        used, rows = set(), []
        for move, attachment in self._find_attachments(moves):
            # Read alone, out of its prefetch group: ``raw`` is computed for
            # the whole group at once, which would load every document of the
            # export. Released from the cache once written, with ``db_datas``
            # that holds it when attachments are stored in the database.
            attachment = attachment.with_prefetch()
            data = attachment.raw or b""
            journal_id = self.journal_id(move)
            name = self._document_name(journal_id, attachment, used)
            with open(os.path.join(folder, name), "wb") as handle:
                handle.write(data)
            rows.append(
                {
                    "Journal_ID": journal_id,
                    "File_Name": name,
                    "SHA256": hashlib.sha256(data).hexdigest(),
                }
            )
            self.counters.documents += 1
            self.counters.documents_size += len(data)
            attachment.invalidate_recordset(["raw", "datas", "db_datas"])
            del data
        listing = os.path.join(directory, fmt.SUPPORTING_DOCUMENTS_LISTING_FILE)
        with open(listing, "wb") as handle:
            fmt.write_table(handle, fmt.SUPPORTING_DOCUMENTS_FIELDS, rows)

    # ------------------------------------------------------------------
    # Whole package
    # ------------------------------------------------------------------

    def build(self, directory):
        """Write the files of the standard (and the documents) in ``directory``."""
        self.counters.off_balance_lines = self.env["account.move.line"].search_count(
            self._base_domain()
            + [
                ("account_id.account_type", "=", "off_balance"),
                ("date", ">=", self.date_from),
                ("date", "<=", self.date_to),
            ]
        )
        move_order = []
        for piece in self.slices:
            with open(os.path.join(directory, piece.gl_file_name), "wb") as handle:
                fmt.write_table(
                    handle, fmt.GL_DETAIL_FIELDS, self._gl_rows(piece, move_order)
                )
            with open(os.path.join(directory, piece.tb_file_name), "wb") as handle:
                fmt.write_table(handle, fmt.TRIAL_BALANCE_FIELDS, self._tb_rows(piece))
        with open(os.path.join(directory, fmt.CHART_OF_ACCOUNTS_FILE), "wb") as handle:
            fmt.write_table(handle, fmt.CHART_OF_ACCOUNTS_FIELDS, self._chart_rows())
        with open(os.path.join(directory, fmt.SOURCE_LISTING_FILE), "wb") as handle:
            fmt.write_table(handle, fmt.SOURCE_LISTING_FIELDS, self._source_rows())
        if self.include_attachments:
            self._write_documents(directory, move_order)

    def control_totals(self, validation, export_date):
        """Readable text for the auditor (written in English, like the standard)."""

        def amount(value):
            return fmt.format_amount(value, self.digits)

        out = [
            "AICPA Audit Data Standards - General Ledger package",
            f"Package format version: {FORMAT_VERSION} "
            "(General Ledger Standard, 2015, with two added columns)",
            f"Company: {self.company.name}",
            f"Business_Unit_Code: {self.business_unit}",
            f"Period: {self.date_from} to {self.date_to}",
            f"Export date: {export_date}",
            f"Currency: {self.currency.name}",
            "",
            "Control totals by fiscal year slice",
        ]
        for piece in self.slices:
            totals = validation.totals.get(piece.key)
            out.append(f"  {piece.gl_file_name} (fiscal year {piece.fiscal_year})")
            if totals is None:
                out.append("    no data")
                continue
            out += [
                f"    Entries: {totals.entries}",
                f"    Lines: {totals.lines}",
                f"    Total debits: {amount(totals.debit)}",
                f"    Total credits: {amount(totals.credit)}",
                f"    Revenue: {amount(totals.revenue)}",
                f"    Expenses: {amount(totals.expenses)}",
                f"    Result: {amount(totals.result)}",
                "    Locked: "
                + ("yes" if piece.locked else "no, the entries may still change"),
            ]
        counters = self.counters
        cleaner = self.cleaner
        documents = f"{counters.documents} ({human_size(counters.documents_size)})"
        out += [
            "",
            "Counters",
            "  Values cleaned (delimiter, line breaks, extra spaces): "
            f"{cleaner.modified}",
            f"  Values cut to the length of their field: {cleaner.truncated}",
            f"  Off-balance-sheet lines excluded: {counters.off_balance_lines}",
            "  Journal_ID made unique (journal code or record number added): "
            f"{counters.unique_journal_ids}",
            "  Entries both reversed and reversing another entry: "
            f"{counters.reversed_and_reversal}",
            f"  Entries reversed more than once: {counters.several_reversals}",
        ]
        if self.include_attachments:
            out.append(f"  Supporting documents: {documents}")
        out += ["", "Added columns (GL_Detail, after Segment05)"]
        out += [f"  {name}: {text}" for name, text in ADDED_COLUMNS_TEXT]
        out += ["", "Level 2 columns left empty"]
        out += [f"  {name}: {', '.join(cols)}" for name, cols in EMPTY_LEVEL2.items()]
        out += ["", "Entered_By"]
        out += [f"  {key}: {name}" for key, name in sorted(self.entered_by.items())]
        tests = (
            "required files and fields; dates and amounts; debits equal credits by "
            "entry, by source and by slice; accounts of GL_Detail in the trial balance "
            "and in the chart of accounts; sources in Source_Listing; beginning "
            "balance plus movements equal ending balance for each account"
        )
        if self.include_attachments:
            tests += "; documents present with a matching SHA-256"
        out += [
            "",
            "Validation tests (section 1.5 of the standard)",
            f"  All passed: {tests}.",
        ]
        return fmt.EOL.join(out) + fmt.EOL


def write_zip(directory, zip_path, stamp_date, remove_files=False):
    """Zip ``directory`` with sorted entries and a fixed time stamp, so that two
    exports of the same data give the same file.

    Each file is copied by chunks; with ``remove_files``, it is deleted once in
    the zip, so that the folder and the zip are not both full size on the disk.
    """
    date_time = (max(stamp_date.year, 1980), stamp_date.month, stamp_date.day, 0, 0, 0)
    paths = []
    for root, _dirs, names in os.walk(directory):
        for name in names:
            path = os.path.join(root, name)
            paths.append(os.path.relpath(path, directory).replace(os.sep, "/"))
    with zipfile.ZipFile(zip_path, "w") as archive:
        for relative in sorted(paths):
            info = zipfile.ZipInfo(relative, date_time=date_time)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            info.create_system = 3
            path = os.path.join(directory, relative)
            info.file_size = os.path.getsize(path)
            with open(path, "rb") as handle, archive.open(info, "w") as target:
                shutil.copyfileobj(handle, target, 1024 * 1024)
            if remove_files:
                os.remove(path)
