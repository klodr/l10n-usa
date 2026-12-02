# Copyright 2026 Altixia LLC
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import hashlib
from datetime import date

from odoo.tests import tagged

from ..tools import ads_validator
from .common import AicpaExportCommon

STANDARD_PREFIXES = (
    "GL_Detail_",
    "Trial_Balance_",
    "Chart_Of_Accounts",
    "Source_Listing",
)


@tagged("post_install", "-at_install")
class TestExportAttachments(AicpaExportCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Attachment = cls.env["ir.attachment"]
        cls.payment = cls.env["account.payment"].create(
            {
                "amount": 150.0,
                "date": date(2023, 9, 30),
                "payment_type": "outbound",
                "partner_type": "supplier",
                "partner_id": cls.partner_b.id,
                "journal_id": cls.bank_journal.id,
            }
        )
        cls.payment.action_post()
        cls.statement_line = cls.env["account.bank.statement.line"].create(
            {
                "journal_id": cls.bank_journal.id,
                "date": date(2023, 10, 15),
                "amount": -25.0,
                "payment_ref": "Bank fee",
            }
        )
        cls.documents = {}
        for record, name, content in (
            (cls.bill_eur, "invoice.pdf", b"%PDF-1.4 vendor bill"),
            (cls.bill_eur, "invoice.pdf", b"%PDF-1.4 vendor bill, page 2"),
            (cls.payment, "receipt.pdf", b"%PDF-1.4 payment receipt"),
            (cls.statement_line, "statement.pdf", b"%PDF-1.4 bank statement"),
            (cls.move_draft, "draft.pdf", b"%PDF-1.4 not exported"),
        ):
            Attachment.create(
                {
                    "name": name,
                    "raw": content,
                    "res_model": record._name,
                    "res_id": record.id,
                }
            )
            cls.documents.setdefault(record, []).append(content)

    def test_documents_in_the_package(self):
        wizard, _data, package = self._export(include_attachments=True)
        self.assertEqual(wizard.attachment_count, 4)
        expected_size = sum(
            len(content)
            for record, contents in self.documents.items()
            if record != self.move_draft
            for content in contents
        )
        self.assertEqual(wizard.attachment_size, expected_size)
        self.assertEqual(ads_validator.validate(package).anomalies, [])
        listing = package.documents_listing.rows
        self.assertEqual(len(listing), 4)
        names = [row["File_Name"] for row in listing]
        self.assertEqual(len(set(names)), 4)
        bill_id = self.bill_eur.name
        safe_bill_id = bill_id.replace("/", "_")
        self.assertIn(f"{safe_bill_id}__invoice.pdf", names)
        self.assertIn(f"{safe_bill_id}__invoice-2.pdf", names)
        by_entry = {row["Journal_ID"] for row in listing}
        self.assertEqual(
            by_entry,
            {bill_id, self.payment.move_id.name, self.statement_line.move_id.name},
        )
        for row in listing:
            content = package.documents[row["File_Name"]].read_bytes()
            self.assertEqual(row["SHA256"], hashlib.sha256(content).hexdigest())
        contents = [document.read_bytes() for document in package.documents.values()]
        self.assertNotIn(b"%PDF-1.4 not exported", contents)

    def test_standard_files_identical_without_documents(self):
        _wizard_1, _data_1, with_documents = self._export(include_attachments=True)
        wizard_2, _data_2, without = self._export(include_attachments=False)
        self.assertEqual(wizard_2.attachment_count, 0)
        self.assertIsNone(without.documents_listing)
        self.assertEqual(without.documents, {})
        for name, content in without.files.items():
            if name.startswith(STANDARD_PREFIXES):
                self.assertEqual(content, with_documents.files[name], name)

    def test_long_document_names(self):
        Attachment = self.env["ir.attachment"]
        for name in ("é" * 200 + ".pdf", "中" * 100 + ".pdf", "a." + "x" * 300):
            Attachment.create(
                {
                    "name": name,
                    "raw": name.encode(),
                    "res_model": "account.move",
                    "res_id": self.move_capital.id,
                }
            )
        _wizard, _data, package = self._export(include_attachments=True)
        self.assertEqual(ads_validator.validate(package).anomalies, [])
        names = [row["File_Name"] for row in package.documents_listing.rows]
        self.assertEqual(len(names), 7)
        for name in names:
            self.assertLessEqual(len(name.encode()), 255)
        self.assertTrue(any(name.endswith("é.pdf") for name in names))

    def test_names_with_line_separators(self):
        """Characters that some readers take for a line break never reach the
        listing: they would cut its row in two."""
        Attachment = self.env["ir.attachment"]
        for name in ("a\u2028b.pdf", "c\u2029d.pdf", "e\x85f.pdf", "g\x7fh.pdf"):
            Attachment.create(
                {
                    "name": name,
                    "raw": name.encode(),
                    "res_model": "account.move",
                    "res_id": self.move_capital.id,
                }
            )
        _wizard, _data, package = self._export(include_attachments=True)
        self.assertEqual(ads_validator.validate(package).anomalies, [])
        names = [row["File_Name"] for row in package.documents_listing.rows]
        self.assertEqual(len(names), 8)
        for name in names:
            self.assertFalse(set(name) & {"\u2028", "\u2029", "\x85", "\x7f"}, name)
        self.assertTrue(any(name.endswith("a_b.pdf") for name in names))
