# Copyright 2026 Altixia LLC
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import io
from datetime import date

from odoo.tests import TransactionCase, tagged

from ..tools import ads_format as fmt


@tagged("post_install", "-at_install")
class TestAdsFormat(TransactionCase):
    def test_columns_of_the_contract(self):
        self.assertEqual(len(fmt.GL_DETAIL_FIELDS), 33)
        self.assertEqual(len(fmt.TRIAL_BALANCE_FIELDS), 19)
        self.assertEqual(len(fmt.CHART_OF_ACCOUNTS_FIELDS), 13)
        self.assertEqual(len(fmt.SOURCE_LISTING_FIELDS), 6)
        # Order of the standard: level 2 fields before Reversal_Indicator,
        # Business_Unit_Code after GL_Account_Description.
        self.assertEqual(fmt.GL_DETAIL_FIELDS.index("Reversal_Indicator"), 24)
        self.assertEqual(fmt.GL_DETAIL_FIELDS.index("Local_Amount"), 22)
        self.assertEqual(
            fmt.GL_DETAIL_FIELDS[-2:], ["Counterparty_ID", "Counterparty_Name"]
        )
        self.assertEqual(fmt.CHART_OF_ACCOUNTS_FIELDS.index("Business_Unit_Code"), 6)
        for level1, fields in (
            (fmt.GL_DETAIL_LEVEL1, fmt.GL_DETAIL_FIELDS),
            (fmt.TRIAL_BALANCE_LEVEL1, fmt.TRIAL_BALANCE_FIELDS),
            (fmt.CHART_OF_ACCOUNTS_LEVEL1, fmt.CHART_OF_ACCOUNTS_FIELDS),
            (fmt.SOURCE_LISTING_LEVEL1, fmt.SOURCE_LISTING_FIELDS),
        ):
            self.assertTrue(set(level1) <= set(fields))

    def test_cleaner(self):
        cleaner = fmt.TextCleaner()
        self.assertEqual(cleaner.clean("A|B\r\nC\tD", "JE_Line_Description"), "A¦B C D")
        self.assertEqual(cleaner.clean('say "hi"', "JE_Line_Description"), 'say "hi"')
        self.assertEqual(cleaner.modified, 1)
        self.assertEqual(len(cleaner.clean("x" * 300, "JE_Line_Description")), 256)
        self.assertEqual(cleaner.truncated, 1)
        self.assertEqual(cleaner.clean(False, "Source"), "")
        self.assertEqual(
            cleaner.clean("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "Source"),
            "ABCDEFGHIJKLMNOPQRSTUVWXY",
        )

    def test_dates_and_amounts(self):
        self.assertEqual(fmt.format_date(date(2023, 1, 5)), "2023-01-05")
        self.assertEqual(fmt.format_date(False), "")
        self.assertEqual(fmt.format_amount(1234567.5, 2), "1234567.50")
        self.assertEqual(fmt.format_amount(-0.0, 2), "0.00")
        self.assertEqual(fmt.format_amount(0.1 + 0.2, 2), "0.30")
        self.assertEqual(fmt.format_amount(2.675, 2), "2.68")
        self.assertEqual(fmt.format_amount(1234.5, 0), "1235")
        self.assertEqual(fmt.format_amount(-12.3456, 3), "-12.346")

    def test_write_table(self):
        handle = io.BytesIO()
        fmt.write_table(handle, ["A", "B"], [{"A": "1"}, {"A": "2", "B": "é"}])
        self.assertEqual(handle.getvalue(), "A|B\r\n1|\r\n2|é\r\n".encode())
        self.assertFalse(handle.getvalue().startswith(b"\xef\xbb\xbf"))
