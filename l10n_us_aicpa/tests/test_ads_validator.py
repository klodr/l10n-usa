# Copyright 2026 Altixia LLC
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import contextlib
import hashlib
import io
import os
import zipfile
from types import SimpleNamespace
from unittest.mock import patch

from odoo.tests import TransactionCase, tagged

from ..tools import ads_format as fmt
from ..tools import ads_validator

GL_NAME = "GL_Detail_20230101_20231231.txt"
TB_NAME = "Trial_Balance_20230101_20231231.txt"


def _table(fields, rows):
    handle = io.BytesIO()
    fmt.write_table(handle, fields, rows)
    return handle.getvalue()


def _gl(journal_id, line, account, amount, indicator, source="MISC", **extra):
    row = {
        "Journal_ID": journal_id,
        "Journal_ID_Line_Number": str(line),
        "JE_Header_Description": "Entry",
        "JE_Line_Description": "Line",
        "Source": source,
        "Business_Unit_Code": "ACME",
        "Effective_Date": "2023-03-01",
        "Fiscal_Year": "2023",
        "Period": "M3",
        "GL_Account_Number": account,
        "Amount": amount,
        "Amount_Credit_Debit_Indicator": indicator,
        "Amount_Currency": "USD",
        "Entered_By": "admin",
        "Entered_Date": "2023-03-01",
    }
    row.update(extra)
    return row


def _tb(account, beginning, ending):
    return {
        "GL_Account_Number": account,
        "Business_Unit_Code": "ACME",
        "Balance_AsOf_Date": "2023-12-31",
        "Fiscal_Year": "2023",
        "Period": "M12",
        "Amount_Beginning": beginning,
        "Amount_Currency": "USD",
        "Amount_Ending": ending,
    }


def _account(code, kind):
    return {
        "GL_Account_Number": code,
        "GL_Account_Name": code,
        "Account_Type": kind,
        "Account_Subtype": "asset_cash",
        "FS_Caption": "Bank and Cash",
        "Business_Unit_Code": "ACME",
    }


class PackageFactory:
    def __init__(self):
        self.gl = [
            _gl("JE1", 1, "101", "100.00", "D"),
            _gl("JE1", 2, "400", "100.00", "C"),
        ]
        self.tb = [
            _tb("101", "50.00", "150.00"),
            _tb("300", "-50.00", "-50.00"),
            _tb("400", "0.00", "-100.00"),
        ]
        self.chart = [
            _account("101", "Assets"),
            _account("300", "Equity"),
            _account("400", "Revenue"),
        ]
        self.sources = [{"Source": "MISC", "Source_Description": "Miscellaneous"}]
        self.documents = {"JE1__bill.pdf": b"%PDF bill"}
        self.listing = [
            {
                "Journal_ID": "JE1",
                "File_Name": "JE1__bill.pdf",
                "SHA256": hashlib.sha256(b"%PDF bill").hexdigest(),
            }
        ]
        self.gl_fields = fmt.GL_DETAIL_FIELDS

    def zip(self):
        handle = io.BytesIO()
        with zipfile.ZipFile(handle, "w") as archive:
            archive.writestr(GL_NAME, _table(self.gl_fields, self.gl))
            archive.writestr(TB_NAME, _table(fmt.TRIAL_BALANCE_FIELDS, self.tb))
            archive.writestr(
                fmt.CHART_OF_ACCOUNTS_FILE,
                _table(fmt.CHART_OF_ACCOUNTS_FIELDS, self.chart),
            )
            archive.writestr(
                fmt.SOURCE_LISTING_FILE, _table(fmt.SOURCE_LISTING_FIELDS, self.sources)
            )
            archive.writestr(
                fmt.SUPPORTING_DOCUMENTS_LISTING_FILE,
                _table(fmt.SUPPORTING_DOCUMENTS_FIELDS, self.listing),
            )
            for name, data in self.documents.items():
                archive.writestr(f"{fmt.SUPPORTING_DOCUMENTS_DIR}/{name}", data)
        return handle.getvalue()

    def validate(self, strict=True):
        return ads_validator.validate(
            ads_validator.read_package(self.zip()), strict=strict
        )


@tagged("post_install", "-at_install")
class TestAdsValidator(TransactionCase):
    def _tests(self, result):
        return {anomaly.test for anomaly in result.anomalies}

    def test_correct_package(self):
        result = PackageFactory().validate()
        self.assertEqual(result.anomalies, [])
        totals = result.totals[("20230101", "20231231")]
        self.assertEqual((totals.entries, totals.lines), (1, 2))
        self.assertEqual(str(totals.debit), "100.00")
        self.assertEqual(str(totals.revenue), "100.00")

    def test_missing_required_value(self):
        factory = PackageFactory()
        factory.gl[0]["Entered_By"] = ""
        self.assertIn("required", self._tests(factory.validate()))

    def test_bad_date_and_amount(self):
        factory = PackageFactory()
        factory.gl[0]["Effective_Date"] = "01/03/2023"
        self.assertIn("date", self._tests(factory.validate()))
        factory = PackageFactory()
        factory.gl[0]["Amount"] = "1,000.00"
        self.assertIn("amount", self._tests(factory.validate()))

    def test_unbalanced_entry(self):
        factory = PackageFactory()
        factory.gl[1]["Amount"] = "90.00"
        anomalies = factory.validate().anomalies
        self.assertTrue(any(a.test == "balance" and a.ref == "JE1" for a in anomalies))

    def test_unbalanced_source(self):
        factory = PackageFactory()
        factory.gl.append(_gl("JE2", 1, "101", "5.00", "D", source="BNK"))
        factory.gl.append(_gl("JE2", 2, "400", "5.00", "C"))
        factory.sources.append({"Source": "BNK", "Source_Description": "Bank"})
        factory.tb = [
            _tb("101", "50.00", "155.00"),
            _tb("300", "-50.00", "-50.00"),
            _tb("400", "0.00", "-105.00"),
        ]
        anomalies = factory.validate().anomalies
        self.assertTrue(any(a.test == "balance" and a.ref == "BNK" for a in anomalies))

    def test_account_missing_from_trial_balance_and_chart(self):
        factory = PackageFactory()
        factory.tb = [row for row in factory.tb if row["GL_Account_Number"] != "400"]
        factory.tb[1]["Amount_Ending"] = "-50.00"
        self.assertIn("trial_balance", self._tests(factory.validate()))
        factory = PackageFactory()
        factory.chart = [
            row for row in factory.chart if row["GL_Account_Number"] != "400"
        ]
        self.assertIn("account", self._tests(factory.validate()))

    def test_source_not_listed(self):
        factory = PackageFactory()
        factory.sources = [{"Source": "OTHER", "Source_Description": "Other"}]
        self.assertIn("source", self._tests(factory.validate()))

    def test_roll_forward(self):
        factory = PackageFactory()
        factory.tb[0]["Amount_Ending"] = "160.00"
        factory.tb[1]["Amount_Ending"] = "-60.00"
        self.assertIn("roll_forward", self._tests(factory.validate()))

    def test_documents(self):
        factory = PackageFactory()
        factory.documents["JE1__bill.pdf"] = b"%PDF changed"
        self.assertIn("documents", self._tests(factory.validate()))
        factory = PackageFactory()
        factory.documents = {}
        self.assertIn("documents", self._tests(factory.validate()))
        factory = PackageFactory()
        factory.listing[0]["Journal_ID"] = "JE9"
        self.assertIn("documents", self._tests(factory.validate()))

    def test_line_separator_inside_a_value(self):
        """Only CR and LF end a row: a package from another program may carry
        other separators inside a description."""
        factory = PackageFactory()
        factory.gl[0]["JE_Line_Description"] = "first\u2028second\x85third\x0cfourth"
        package = ads_validator.read_package(factory.zip())
        self.assertEqual(ads_validator.validate(package).anomalies, [])
        row = package.slices[0].gl.rows[0]
        self.assertEqual(
            row["JE_Line_Description"], "first\u2028second\x85third\x0cfourth"
        )

    def test_documents_read_on_demand(self):
        """The documents stay in the zip or the folder: the package knows their
        size and the check of their SHA-256 never loads one whole."""
        package = ads_validator.read_package(PackageFactory().zip())
        document = package.documents["JE1__bill.pdf"]
        self.assertIsInstance(document, ads_validator.Document)
        self.assertEqual(document.size, len(b"%PDF bill"))
        self.assertEqual(document.read_bytes(), b"%PDF bill")
        self.assertEqual(document.sha256(), hashlib.sha256(b"%PDF bill").hexdigest())
        with patch.object(
            ads_validator.Document, "read_bytes", side_effect=AssertionError
        ):
            self.assertEqual(ads_validator.validate(package).anomalies, [])

    def test_documents_hashed_by_chunks(self):
        """The SHA-256 of a document is computed by reads of CHUNK_SIZE at
        most, never by one read of the whole file."""
        data = os.urandom(ads_validator.CHUNK_SIZE * 2 + 10)
        factory = PackageFactory()
        factory.documents = {"JE1__bill.pdf": data}
        factory.listing[0]["SHA256"] = hashlib.sha256(data).hexdigest()
        package = ads_validator.read_package(factory.zip())
        original = ads_validator.Document.open
        sizes = []

        @contextlib.contextmanager
        def bounded_open(document):
            with original(document) as handle:

                def bounded_read(size=-1):
                    if size is None or size < 0 or size > ads_validator.CHUNK_SIZE:
                        raise AssertionError(f"read of the whole document: {size}")
                    sizes.append(size)
                    return handle.read(size)

                yield SimpleNamespace(read=bounded_read)

        with patch.object(ads_validator.Document, "open", bounded_open):
            self.assertEqual(ads_validator.validate(package).anomalies, [])
        self.assertGreaterEqual(len(sizes), 3)

    def test_column_order(self):
        factory = PackageFactory()
        fields = list(fmt.GL_DETAIL_FIELDS)
        fields.remove("Reversal_Indicator")
        fields.insert(15, "Reversal_Indicator")
        factory.gl_fields = fields
        self.assertIn("header", self._tests(factory.validate(strict=True)))
        # A package from another program: level 1 fields only, in another order.
        factory = PackageFactory()
        factory.gl_fields = list(reversed(fmt.GL_DETAIL_LEVEL1))
        self.assertEqual(factory.validate(strict=False).anomalies, [])

    def test_missing_files(self):
        handle = io.BytesIO()
        with zipfile.ZipFile(handle, "w") as archive:
            archive.writestr(GL_NAME, _table(fmt.GL_DETAIL_FIELDS, []))
        result = ads_validator.validate(ads_validator.read_package(handle.getvalue()))
        self.assertIn("files", self._tests(result))
