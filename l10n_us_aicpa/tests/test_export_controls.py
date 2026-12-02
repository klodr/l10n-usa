# Copyright 2026 Altixia LLC
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests import tagged

from ..tools import ads_builder
from .common import AicpaExportCommon


@tagged("post_install", "-at_install")
class TestExportControls(AicpaExportCommon):
    def test_control_totals(self):
        wizard, _data, package = self._export()
        report = package.files["Control_Totals.txt"].decode()
        self.assertEqual(report, wizard.control_report)
        for text in (
            "Company: company_1_data",
            "Period: 2023-01-01 to 2025-12-31",
            "GL_Detail_20230101_20231231.txt (fiscal year 2023)",
            "Revenue: 1500.00",
            "Expenses: 180.00",
            "Result: 1320.00",
            "Result: 2300.00",
            "Result: 1100.00",
            "Locked: no, the entries may still change",
            "Counterparty_ID:",
            "Counterparty_Name:",
            "Level 2 columns left empty",
            "GL_Detail: Entered_Time, Approved_By",
            f"{self.env.user.login}: {self.env.user.name}",
            "All passed",
        ):
            self.assertIn(text, report)
        self.assertNotIn("Odoo", report)

    def test_locked_slice(self):
        self.company.sudo().fiscalyear_lock_date = "2023-12-31"
        wizard, _data, package = self._export()
        report = package.files["Control_Totals.txt"].decode()
        self.assertEqual(report.count("Locked: yes"), 1)
        self.assertIn(
            "2023-01-01 to 2023-12-31: fiscal year 2023, locked", wizard.slice_summary
        )
        self.assertIn("fiscal year 2024, not locked", wizard.slice_summary)

    def test_faulty_builder_is_refused(self):
        original = ads_builder.AdsBuilder._gl_rows

        def doubled(builder, piece, move_order):
            rows = list(original(builder, piece, move_order))
            if rows:
                rows.append(dict(rows[0]))
            return iter(rows)

        wizard = self._wizard("2023-01-01", "2025-12-31")
        wizard.action_check()
        with patch.object(ads_builder.AdsBuilder, "_gl_rows", doubled):
            with self.assertRaises(UserError) as error:
                wizard.action_export()
        message = str(error.exception)
        self.assertIn("The package was not produced", message)
        self.assertIn("2023-01-01..2023-12-31", message)
        self.assertIn(self.move_capital.name, message)
        self.assertFalse(wizard.package)
        self.assertEqual(wizard.state, "checked")
