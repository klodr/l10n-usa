# Copyright 2026 Altixia LLC
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Memory and disk used by an export with supporting documents."""

import os
import tempfile
import tracemalloc
import zipfile
from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests import tagged

from ..tools import ads_builder
from .common import AicpaExportCommon

DOCUMENT_SIZE = 4 * 1024 * 1024


@tagged("post_install", "-at_install")
class TestExportResources(AicpaExportCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.attachments = cls.env["ir.attachment"]
        for number in range(3):
            cls.attachments |= cls.env["ir.attachment"].create(
                {
                    "name": f"scan-{number}.pdf",
                    "raw": os.urandom(1024),
                    "res_model": "account.move",
                    "res_id": cls.move_capital.id,
                }
            )

    def _checked_wizard(self):
        wizard = self._wizard(date(2023, 1, 1), date(2025, 12, 31), True)
        wizard.action_check()
        self.env.invalidate_all()
        return wizard

    def test_documents_read_one_at_a_time(self):
        """Each document is read alone and released once written: reading
        the first one must not load the documents of the whole export."""
        Attachment = type(self.env["ir.attachment"])
        original = Attachment._compute_raw
        batches = []

        def compute_raw(records):
            if records & self.attachments:
                batches.append(len(records))
            return original(records)

        wizard = self._checked_wizard()
        with patch.object(Attachment, "_compute_raw", compute_raw):
            wizard.action_export()
        self.assertEqual(batches, [1, 1, 1])
        raw = self.attachments._fields["raw"]
        for attachment in self.attachments:
            self.assertFalse(self.env.cache.contains(attachment, raw))

    def test_documents_stored_in_the_database(self):
        """A document kept in the database (``ir_attachment.location`` set to
        ``db``) is read from ``db_datas``: it is released from the cache too."""
        self.env["ir.config_parameter"].sudo().set_param("ir_attachment.location", "db")
        stored = self.env["ir.attachment"].create(
            {
                "name": "in-database.pdf",
                "raw": os.urandom(1024),
                "res_model": "account.move",
                "res_id": self.move_capital.id,
            }
        )
        self.assertTrue(stored.db_datas)
        self.assertFalse(stored.store_fname)
        wizard = self._checked_wizard()
        wizard.action_export()
        for name in ("db_datas", "raw", "datas"):
            field = stored._fields[name]
            self.assertFalse(self.env.cache.contains(stored, field), name)

    def test_size_above_32_bits(self):
        """The documents of a period may weigh more than 2 GB in all."""
        wizard = self._wizard(date(2023, 1, 1), date(2025, 12, 31), True)
        size = 3 * 1024**3
        wizard.attachment_size = size
        wizard.flush_recordset()
        wizard.invalidate_recordset()
        self.assertEqual(wizard.attachment_size, size)
        self.assertEqual(wizard.attachment_size_display, "3.0 GB")

    def test_not_enough_temporary_space(self):
        """The export says so before writing anything, instead of failing in
        the middle of the package."""
        wizard = self._checked_wizard()
        full = SimpleNamespace(total=10**12, used=10**12, free=1000)
        with (
            patch.object(ads_builder.AdsBuilder, "build") as build,
            patch("shutil.disk_usage", return_value=full),
            self.assertRaises(UserError) as caught,
        ):
            wizard.action_export()
        build.assert_not_called()
        self.assertIn(tempfile.gettempdir(), str(caught.exception))
        self.assertIn("TMPDIR", str(caught.exception))
        self.assertFalse(wizard.package)

    def test_space_for_the_largest_document_twice(self):
        """While a document goes into the zip, it is on the disk twice: the
        space check counts the largest one once more."""
        wizard = self._checked_wizard()
        size = 1024**3
        counts = {
            "entry_count": 1,
            "line_count": 0,
            "attachment_count": 1,
            "attachment_size": size,
            "attachment_largest": size,
        }
        disk = SimpleNamespace(total=10**13, used=0, free=int(1.5 * size))
        with (
            patch.object(ads_builder.AdsBuilder, "check", return_value=counts),
            patch.object(ads_builder.AdsBuilder, "build") as build,
            patch("shutil.disk_usage", return_value=disk),
            self.assertRaises(UserError),
        ):
            wizard.action_export()
        build.assert_not_called()

    def test_zip_frees_the_written_files(self):
        """Each file leaves the work folder once it is in the zip, so that the
        folder and the zip are not both full size on the disk."""
        with tempfile.TemporaryDirectory() as tmp:
            folder = os.path.join(tmp, "package")
            os.makedirs(os.path.join(folder, "Supporting_Documents"))
            files = {"a.txt": b"a" * 10, "Supporting_Documents/b.pdf": b"b" * 20}
            for name, data in files.items():
                with open(os.path.join(folder, name), "wb") as handle:
                    handle.write(data)
            zip_path = os.path.join(tmp, "package.zip")
            ads_builder.write_zip(
                folder, zip_path, date(2025, 12, 31), remove_files=True
            )
            left = [names for _root, _dirs, names in os.walk(folder) if names]
            self.assertEqual(left, [])
            with zipfile.ZipFile(zip_path) as archive:
                self.assertEqual(
                    {name: archive.read(name) for name in archive.namelist()}, files
                )

    def test_memory_of_an_export(self):
        """The peak of memory of an export stays near the size of its largest
        document or of the package, not several times the package."""
        self.env["ir.attachment"].create(
            {
                "name": "large-scan.pdf",
                "raw": os.urandom(DOCUMENT_SIZE),
                "res_model": "account.move",
                "res_id": self.move_capital.id,
            }
        )
        wizard = self._checked_wizard()
        tracemalloc.start()
        try:
            start = tracemalloc.get_traced_memory()[0]
            wizard.action_export()
            peak = tracemalloc.get_traced_memory()[1] - start
        finally:
            tracemalloc.stop()
        self.assertTrue(wizard.package)
        self.assertLess(peak, 2 * DOCUMENT_SIZE, f"peak {peak} bytes")
