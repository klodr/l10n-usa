# Copyright 2026 Altixia LLC
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import base64
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from odoo.tests import tagged

from ..tools import ads_builder, ads_validator
from ..tools import ads_format as fmt
from .common import AicpaExportCommon


@tagged("post_install", "-at_install")
class TestExportContent(AicpaExportCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.wizard, cls.data, cls.package = cls._export_class()

    @classmethod
    def _export_class(cls):
        wizard = cls.env["l10n.us.aicpa.export"].create(
            {
                "company_id": cls.company.id,
                "date_from": date(2023, 1, 1),
                "date_to": date(2025, 12, 31),
                "include_attachments": False,
            }
        )
        wizard.action_check()
        wizard.action_export()
        data = base64.b64decode(wizard.package)
        return wizard, data, ads_validator.read_package(data)

    def _rows(self, move, year=2023):
        piece = self._slice(self.package, date(year, 1, 1), date(year, 12, 31))
        journal_id = move.name
        return [
            row
            for row in piece.gl.rows
            if row["Journal_ID"].split(" [")[0] == journal_id
        ]

    def test_files_and_slices(self):
        names = set(self.package.files)
        for year in (2023, 2024, 2025):
            self.assertIn(f"GL_Detail_{year}0101_{year}1231.txt", names)
            self.assertIn(f"Trial_Balance_{year}0101_{year}1231.txt", names)
        self.assertIn("Chart_Of_Accounts.txt", names)
        self.assertIn("Source_Listing.txt", names)
        self.assertIn("Control_Totals.txt", names)
        self.assertNotIn("Supporting_Documents_Listing.txt", names)
        self.assertEqual(
            self.wizard.package_name, "ADS_company-1-data_20230101_20251231.zip"
        )
        self.assertEqual(self.wizard.state, "done")
        result = ads_validator.validate(self.package)
        self.assertEqual(result.anomalies, [])

    def test_headers_in_the_order_of_the_standard(self):
        piece = self._slice(self.package, date(2023, 1, 1), date(2023, 12, 31))
        self.assertEqual(piece.gl.header, fmt.GL_DETAIL_FIELDS)
        self.assertEqual(piece.tb.header, fmt.TRIAL_BALANCE_FIELDS)
        self.assertEqual(self.package.chart.header, fmt.CHART_OF_ACCOUNTS_FIELDS)
        self.assertEqual(self.package.sources.header, fmt.SOURCE_LISTING_FIELDS)
        raw = self.package.files["GL_Detail_20230101_20231231.txt"]
        self.assertTrue(raw.endswith(b"\r\n"))
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))

    def test_posted_lines_of_the_company_only(self):
        piece = self._slice(self.package, date(2023, 1, 1), date(2023, 12, 31))
        journal_ids = {row["Journal_ID"] for row in piece.gl.rows}
        exported = (
            self.move_capital
            | self.move_sale
            | self.move_collect
            | self.move_rent
            | self.move_rent_reversal
            | self.bill_eur
            | self.move_dup_1
            | self.move_dup_2
        )
        expected_lines = sum(len(move.line_ids) for move in exported)
        self.assertEqual(len(piece.gl.rows), expected_lines)
        self.assertEqual(len(journal_ids), len(exported))
        amounts = {row["Amount"] for gl in self.package.slices for row in gl.gl.rows}
        # draft, cancelled, other company, branch, before and after the period
        for amount in (
            "999.00",
            "777.00",
            "333.00",
            "444.00",
            "2000.00",
            "5.00",
            "50.00",
        ):
            self.assertNotIn(amount, amounts)
        self.assertEqual(self.package.business_units, {"company_1_data"})

    def test_line_values(self):
        rows = self._rows(self.move_sale)
        receivable, revenue = rows
        self.assertEqual(receivable["Journal_ID_Line_Number"], "1")
        self.assertEqual(revenue["Journal_ID_Line_Number"], "2")
        self.assertEqual(receivable["JE_Header_Description"], "Invoice A¦1 second line")
        self.assertEqual(
            receivable["JE_Line_Description"], "Invoice A¦1 second line — partner_a"
        )
        self.assertEqual(len(revenue["JE_Line_Description"]), 256)
        self.assertEqual(receivable["Source"], self.misc.code)
        self.assertEqual(receivable["Effective_Date"], "2023-03-10")
        self.assertEqual(receivable["Fiscal_Year"], "2023")
        self.assertEqual(receivable["Period"], "M3")
        self.assertEqual(receivable["GL_Account_Number"], self.receivable.code)
        self.assertEqual(
            (receivable["Amount"], receivable["Amount_Credit_Debit_Indicator"]),
            ("1500.00", "D"),
        )
        self.assertEqual(
            (revenue["Amount"], revenue["Amount_Credit_Debit_Indicator"]),
            ("1500.00", "C"),
        )
        self.assertEqual(receivable["Amount_Currency"], "USD")
        self.assertEqual(receivable["Entered_By"], self.env.user.login)
        self.assertEqual(
            receivable["Entered_Date"], str(self.move_sale.create_date.date())
        )
        self.assertEqual(receivable["Counterparty_ID"], str(self.partner_a.id))
        self.assertEqual(receivable["Counterparty_Name"], "partner_a")
        self.assertEqual(
            (revenue["Counterparty_ID"], revenue["Counterparty_Name"]), ("", "")
        )
        header = self._rows(self.move_capital)[0]["JE_Header_Description"]
        self.assertEqual(header, "Capital contribution")

    def test_zero_line_on_debit(self):
        zero = [row for row in self._rows(self.move_rent) if row["Amount"] == "0.00"]
        self.assertEqual(len(zero), 1)
        self.assertEqual(zero[0]["Amount_Credit_Debit_Indicator"], "D")

    def test_reversal(self):
        for row in self._rows(self.move_rent):
            self.assertEqual(row["Reversal_Indicator"], "1")
            self.assertEqual(row["Reversal_Journal_ID"], self.move_rent_reversal.name)
        for row in self._rows(self.move_rent_reversal):
            self.assertEqual(row["Reversal_Indicator"], "2")
            self.assertEqual(row["Reversal_Journal_ID"], "")
        for row in self._rows(self.move_capital):
            self.assertEqual(
                (row["Reversal_Indicator"], row["Reversal_Journal_ID"]), ("", "")
            )

    def test_foreign_currency(self):
        rows = self._rows(self.bill_eur)
        # partner_b pays 30% then 70%: two lines on the payable account
        payables = [r for r in rows if r["Amount_Credit_Debit_Indicator"] == "C"]
        expense = next(r for r in rows if r["Amount_Credit_Debit_Indicator"] == "D")
        self.assertEqual(len(payables), 2)
        self.assertEqual(sum(Decimal(r["Amount"]) for r in payables), Decimal("150.00"))
        self.assertEqual(
            sum(Decimal(r["Local_Amount"]) for r in payables), Decimal("300.00")
        )
        for row in payables:
            self.assertEqual(row["Local_Amount_Currency"], "EUR")
            self.assertEqual(row["Counterparty_Name"], "partner_b")
            self.assertEqual(Decimal(row["Local_Amount"]), 2 * Decimal(row["Amount"]))
        self.assertEqual(
            (expense["Amount"], expense["Amount_Credit_Debit_Indicator"]),
            ("150.00", "D"),
        )
        self.assertEqual(
            (expense["Local_Amount"], expense["Local_Amount_Currency"]),
            ("300.00", "EUR"),
        )
        for row in self._rows(self.move_capital):
            self.assertEqual(
                (row["Local_Amount"], row["Local_Amount_Currency"]), ("", "")
            )

    def test_same_number_in_two_journals(self):
        piece = self._slice(self.package, date(2023, 1, 1), date(2023, 12, 31))
        journal_ids = {row["Journal_ID"] for row in piece.gl.rows}
        self.assertIn(f"JV/2023/0001 [{self.misc.code}]", journal_ids)
        self.assertIn("JV/2023/0001 [MSC2]", journal_ids)
        self.assertNotIn("JV/2023/0001", journal_ids)

    def test_trial_balance_against_independent_computation(self):
        for year in (2023, 2024, 2025):
            first, last = date(year, 1, 1), date(year, 12, 31)
            piece = self._slice(self.package, first, last)
            beginning, ending = self._expected_balances(first, last, first)
            tb = {row["GL_Account_Number"]: row for row in piece.tb.rows}
            for code in set(beginning) | set(ending):
                if not beginning[code] and not ending[code] and code not in tb:
                    continue
                self.assertEqual(
                    Decimal(tb[code]["Amount_Beginning"]), beginning[code], code
                )
                self.assertEqual(Decimal(tb[code]["Amount_Ending"]), ending[code], code)
            for row in piece.tb.rows:
                self.assertEqual(row["Balance_AsOf_Date"], f"{year}-12-31")
                self.assertEqual(
                    (row["Fiscal_Year"], row["Period"]), (str(year), "M12")
                )
        # Profit of 2022 carried to the unaffected earnings account, revenue reset.
        piece = self._slice(self.package, date(2023, 1, 1), date(2023, 12, 31))
        tb = {row["GL_Account_Number"]: row for row in piece.tb.rows}
        unaffected = self.company.get_unaffected_earnings_account()
        self.assertEqual(tb[unaffected.code]["Amount_Beginning"], "-2000.00")
        self.assertEqual(tb[self.revenue.code]["Amount_Beginning"], "0.00")
        self.assertEqual(tb[self.bank.code]["Amount_Beginning"], "2000.00")

    def test_results_by_year(self):
        result = ads_validator.validate(self.package)
        expected = {
            "2023": ("1500.00", "180.00"),
            "2024": ("3000.00", "700.00"),
            "2025": ("1200.00", "100.00"),
        }
        for (start, _end), totals in result.totals.items():
            revenue, expenses = expected[start[:4]]
            self.assertEqual(f"{totals.revenue:f}", revenue)
            self.assertEqual(f"{totals.expenses:f}", expenses)

    def test_chart_of_accounts_and_sources(self):
        chart = {row["GL_Account_Number"]: row for row in self.package.chart.rows}
        self.assertNotIn(self.off_1.code, chart)
        self.assertNotIn(self.off_2.code, chart)
        receivable = chart[self.receivable.code]
        self.assertEqual(
            (
                receivable["Account_Type"],
                receivable["Account_Subtype"],
                receivable["FS_Caption"],
            ),
            ("Assets", "asset_receivable", "Receivable"),
        )
        self.assertEqual(chart[self.revenue.code]["Account_Type"], "Revenue")
        self.assertEqual(chart[self.capital.code]["Account_Type"], "Equity")
        self.assertEqual(
            chart[self.capital.code]["Business_Unit_Code"], "company_1_data"
        )
        codes = [row["GL_Account_Number"] for row in self.package.chart.rows]
        self.assertEqual(codes, sorted(codes))
        sources = {row["Source"]: row for row in self.package.sources.rows}
        self.assertEqual(sources["MSC2"]["ERP_Subledger_Module"], "Miscellaneous")
        self.assertEqual(
            sources[self.bank_journal.code]["ERP_Subledger_Module"], "Bank"
        )
        self.assertNotIn("BRM", sources)

    def test_control_totals_counters(self):
        report = self.package.files["Control_Totals.txt"].decode()
        self.assertIn("Off-balance-sheet lines excluded: 2", report)
        self.assertIn(
            "Journal_ID made unique (journal code or record number added): 2", report
        )
        self.assertIn("Values cut to the length of their field: 1", report)
        self.assertNotIn("Odoo", report)

    def test_non_calendar_fiscal_year(self):
        self.company.sudo().write(
            {"fiscalyear_last_month": "6", "fiscalyear_last_day": 30}
        )
        _wizard, _data, package = self._export(date(2023, 1, 1), date(2024, 12, 31))
        keys = [piece.key for piece in package.slices]
        self.assertEqual(
            keys,
            [
                ("20230101", "20230630"),
                ("20230701", "20240630"),
                ("20240701", "20241231"),
            ],
        )
        self.assertEqual(ads_validator.validate(package).anomalies, [])
        first = self._slice(package, date(2023, 1, 1), date(2023, 6, 30))
        capital = next(
            r for r in first.gl.rows if r["Journal_ID"] == self.move_capital.name
        )
        self.assertEqual((capital["Fiscal_Year"], capital["Period"]), ("2023", "M7"))
        second = self._slice(package, date(2023, 7, 1), date(2024, 6, 30))
        bill = next(r for r in second.gl.rows if r["Journal_ID"] == self.bill_eur.name)
        self.assertEqual((bill["Fiscal_Year"], bill["Period"]), ("2024", "M3"))
        tb_first = {row["GL_Account_Number"]: row for row in first.tb.rows}
        # Revenue of September 2022 belongs to the fiscal year that started on
        # July 1, 2022: it is in the beginning balance of the revenue account.
        self.assertEqual(tb_first[self.revenue.code]["Amount_Beginning"], "-2000.00")
        self.assertEqual(tb_first[self.revenue.code]["Period"], "M12")
        tb_second = {row["GL_Account_Number"]: row for row in second.tb.rows}
        unaffected = self.company.get_unaffected_earnings_account()
        # 2000 of 2022 plus 1500 - 400 of the first half of 2023
        self.assertEqual(tb_second[unaffected.code]["Amount_Beginning"], "-3100.00")
        self.assertEqual(tb_second[self.revenue.code]["Amount_Beginning"], "0.00")
        for piece, fiscal_year_start in (
            (first, date(2022, 7, 1)),
            (second, date(2023, 7, 1)),
        ):
            beginning, ending = self._expected_balances(
                piece.date_from, piece.date_to, fiscal_year_start
            )
            tb = {row["GL_Account_Number"]: row for row in piece.tb.rows}
            for code, value in ending.items():
                if value or code in tb:
                    self.assertEqual(Decimal(tb[code]["Amount_Ending"]), value, code)
                    self.assertEqual(
                        Decimal(tb[code]["Amount_Beginning"]), beginning[code], code
                    )

    def test_long_numbers_stay_unique(self):
        # Two numbers that differ only after the 100th character, and one long
        # number used in two journals: all four entries keep their own Journal_ID.
        prefix = "L" * 95
        moves = (
            self._entry(
                date(2023, 12, 1),
                [(self.expense, 1), (self.bank, -1)],
                name=f"{prefix}/2023/0001",
            )
            | self._entry(
                date(2023, 12, 1),
                [(self.expense, 2), (self.bank, -2)],
                name=f"{prefix}/2023/0002",
            )
            | self._entry(
                date(2023, 12, 2),
                [(self.expense, 3), (self.bank, -3)],
                name="M" * 95 + "/2023/0003",
            )
            | self._entry(
                date(2023, 12, 2),
                [(self.expense, 4), (self.bank, -4)],
                name="M" * 95 + "/2023/0003",
                journal=self.misc_2,
            )
            | self._entry(
                date(2023, 12, 3),
                [(self.expense, 5), (self.bank, -5)],
                name="P|Q/2023/0001",
            )
        )
        _wizard, _data, package = self._export(date(2023, 1, 1), date(2023, 12, 31))
        self.assertEqual(ads_validator.validate(package).anomalies, [])
        rows = self._slice(package, date(2023, 1, 1), date(2023, 12, 31)).gl.rows
        ids = {
            row["Journal_ID"]
            for row in rows
            if row["Amount"] in ("1.00", "2.00", "3.00", "4.00", "5.00")
        }
        self.assertEqual(len(ids), len(moves))
        for journal_id in ids:
            self.assertLessEqual(len(journal_id), 100)
            self.assertNotIn("|", journal_id)
        for move in moves:
            lines = [r for r in rows if r["Journal_ID"].endswith(f"#{move.id}")]
            self.assertEqual(len(lines), 2, move.name)
            self.assertEqual([r["Journal_ID_Line_Number"] for r in lines], ["1", "2"])

    def test_journal_id_collisions(self):
        """Generated numbers never take a number already in the package."""
        builder = ads_builder.AdsBuilder(
            self.env, self.company, date(2023, 1, 1), date(2023, 12, 31)
        )
        builder._duplicate_names = {"X/2023/0001"}
        builder._journal_codes = {1: "A|B", 2: "MSC"}

        def move(record_id, name, journal=1):
            return SimpleNamespace(
                id=record_id, name=name, journal_id=SimpleNamespace(id=journal)
            )

        literal = builder.journal_id(move(100, "P¦Q/2023/0001 #200"))
        generated = builder.journal_id(move(200, "P|Q/2023/0001"))
        literal_2 = builder.journal_id(move(300, "P¦Q/2023/0001 #400 #400-2"))
        other = builder.journal_id(move(400, "P|Q/2023/0001 #400"))
        in_a = builder.journal_id(move(500, "X/2023/0001", journal=1))
        in_b = builder.journal_id(move(600, "X/2023/0001", journal=2))
        numbers = [literal, generated, literal_2, other, in_a, in_b]
        self.assertEqual(len(set(numbers)), len(numbers), numbers)
        self.assertEqual(literal, "P¦Q/2023/0001 #200")
        self.assertEqual(in_a, "X/2023/0001 [A¦B]")
        self.assertEqual(in_b, "X/2023/0001 [MSC]")
        for number in numbers:
            self.assertNotIn("|", number)
            self.assertLessEqual(len(number), 100)
        # the same entry always gets the same number
        self.assertEqual(builder.journal_id(move(200, "P|Q/2023/0001")), generated)
