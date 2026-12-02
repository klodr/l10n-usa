# Copyright 2026 Altixia LLC
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Test data shared by the tests of the export, and by the import module.

Company A (calendar fiscal year) has posted entries over 2022 to 2026: a
reversed entry, a vendor bill in EUR, a zero line, an off-balance-sheet entry,
labels with the delimiter, a line break and more than 256 characters, two
entries with the same number in two journals, a draft and a cancelled entry.
The second company and a branch of company A have entries on the same dates,
which must never be exported with company A.
"""

import base64
from collections import defaultdict
from datetime import date
from decimal import Decimal

from odoo import Command

from odoo.addons.account.tests.common import AccountTestInvoicingCommon

from ..tools import ads_format, ads_validator

PROFIT_AND_LOSS = (
    "income",
    "income_other",
    "expense",
    "expense_depreciation",
    "expense_direct_cost",
)


class AicpaExportCommon(AccountTestInvoicingCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.user.sudo().groups_id = [
            Command.link(cls.env.ref("base.group_allow_export").id)
        ]
        cls.company = cls.company_data["company"]
        cls.company.sudo().write(
            {"fiscalyear_last_month": "12", "fiscalyear_last_day": 31}
        )
        cls.misc = cls.company_data["default_journal_misc"]
        cls.bank_journal = cls.company_data["default_journal_bank"]
        cls.bank = cls.bank_journal.default_account_id
        cls.revenue = cls.company_data["default_account_revenue"]
        cls.expense = cls.company_data["default_account_expense"]
        cls.receivable = cls.company_data["default_account_receivable"]
        cls.payable = cls.company_data["default_account_payable"]
        Account = cls.env["account.account"]
        cls.capital = Account.create(
            {"code": "301100", "name": "Members' Capital", "account_type": "equity"}
        )
        cls.off_1 = Account.create(
            {
                "code": "OB0001",
                "name": "Guarantees given",
                "account_type": "off_balance",
            }
        )
        cls.off_2 = Account.create(
            {
                "code": "OB0002",
                "name": "Guarantees counterpart",
                "account_type": "off_balance",
            }
        )
        cls.misc_2 = cls.env["account.journal"].create(
            {"name": "Second Miscellaneous", "code": "MSC2", "type": "general"}
        )
        cls.eur = cls.setup_other_currency("EUR")
        cls.long_label = "Consulting " + "x" * 300

        entry = cls._entry
        cls.move_before = entry(
            date(2022, 9, 1), [(cls.bank, 2000), (cls.revenue, -2000)]
        )
        cls.move_capital = entry(
            date(2023, 1, 15),
            [(cls.bank, 10000), (cls.capital, -10000)],
            ref="Capital contribution",
        )
        cls.move_sale = entry(
            date(2023, 3, 10),
            [
                (cls.receivable, 1500, "Invoice A|1\nsecond line", cls.partner_a),
                (cls.revenue, -1500, cls.long_label),
            ],
        )
        cls.move_collect = entry(
            date(2023, 4, 5),
            [
                (cls.bank, 1500, "Collection"),
                (cls.receivable, -1500, "Collection", cls.partner_a),
            ],
        )
        cls.move_rent = entry(
            date(2023, 6, 30),
            [
                (cls.expense, 400, "Rent"),
                (cls.bank, -400, "Rent"),
                (cls.expense, 0, "zero line"),
            ],
            ref="Rent June",
        )
        cls.move_rent_reversal = cls.move_rent._reverse_moves(
            [{"date": date(2023, 7, 1), "ref": "Reversal of Rent June"}]
        )
        cls.move_rent_reversal.action_post()
        cls.move_off_balance = entry(
            date(2023, 8, 20), [(cls.off_1, 50), (cls.off_2, -50)]
        )
        cls.bill_eur = cls.init_invoice(
            "in_invoice",
            partner=cls.partner_b,
            invoice_date="2023-09-12",
            amounts=[300.0],
            taxes=[],
            currency=cls.eur,
            post=True,
        )
        cls.move_dup_1 = entry(
            date(2023, 10, 1), [(cls.expense, 10), (cls.bank, -10)], name="JV/2023/0001"
        )
        cls.move_dup_2 = entry(
            date(2023, 10, 2),
            [(cls.expense, 20), (cls.bank, -20)],
            name="JV/2023/0001",
            journal=cls.misc_2,
        )
        cls.move_draft = entry(
            date(2023, 11, 1), [(cls.expense, 999), (cls.bank, -999)], post=False
        )
        cls.move_cancelled = entry(
            date(2023, 11, 2), [(cls.expense, 777), (cls.bank, -777)]
        )
        cls.move_cancelled.button_draft()
        cls.move_cancelled.button_cancel()
        cls.move_2024_sale = entry(
            date(2024, 2, 1),
            [
                (cls.bank, 3000, "Consulting"),
                (cls.revenue, -3000, "Consulting", cls.partner_b),
            ],
        )
        cls.move_2024_cost = entry(
            date(2024, 5, 15), [(cls.expense, 700), (cls.bank, -700)]
        )
        cls.move_2025_sale = entry(
            date(2025, 3, 3), [(cls.bank, 1200), (cls.revenue, -1200)]
        )
        cls.move_2025_cost = entry(
            date(2025, 12, 31), [(cls.expense, 100), (cls.bank, -100)]
        )
        cls.move_after = entry(date(2026, 1, 5), [(cls.bank, 5), (cls.revenue, -5)])

        # Another company and a branch of company A, on the same dates.
        cls.company_data_2 = cls.setup_other_company()
        company_2 = cls.company_data_2["company"]
        cls.move_company_2 = cls._entry(
            date(2023, 5, 5),
            [
                (cls.company_data_2["default_journal_bank"].default_account_id, 333),
                (cls.company_data_2["default_account_revenue"], -333),
            ],
            journal=cls.company_data_2["default_journal_misc"],
            company=company_2,
        )
        cls.branch = (
            cls.env["res.company"]
            .sudo()
            .create({"name": "Branch of company A", "parent_id": cls.company.id})
        )
        cls.env.user.sudo().company_ids = [Command.link(cls.branch.id)]
        branch_journal = (
            cls.env["account.journal"]
            .with_company(cls.branch)
            .create({"name": "Branch Miscellaneous", "code": "BRM", "type": "general"})
        )
        cls.move_branch = cls._entry(
            date(2023, 5, 6),
            [(cls.expense, 444), (cls.bank, -444)],
            journal=branch_journal,
            company=cls.branch,
        )

    @classmethod
    def _entry(
        cls, day, lines, ref=None, name=None, journal=None, company=None, post=True
    ):
        """Create an entry; a line is (account, balance[, label[, partner]])."""
        line_vals = []
        for line in lines:
            account, balance = line[0], line[1]
            label = line[2] if len(line) > 2 else None
            partner = line[3] if len(line) > 3 else None
            line_vals.append(
                Command.create(
                    {
                        "account_id": account.id,
                        "debit": max(balance, 0),
                        "credit": max(-balance, 0),
                        "name": label,
                        "partner_id": partner.id if partner else False,
                    }
                )
            )
        vals = {
            "move_type": "entry",
            "date": day,
            "journal_id": (journal or cls.misc).id,
            "ref": ref,
            "line_ids": line_vals,
        }
        if name:
            vals["name"] = name
        move = cls.env["account.move"].with_company(company or cls.company).create(vals)
        if post:
            move.action_post()
        return move

    # ------------------------------------------------------------------
    # Export helpers
    # ------------------------------------------------------------------

    def _wizard(
        self, date_from, date_to, include_attachments=False, company=None, user=None
    ):
        model = self.env["l10n.us.aicpa.export"]
        if user:
            model = model.with_user(user)
        return model.create(
            {
                "company_id": (company or self.company).id,
                "date_from": date_from,
                "date_to": date_to,
                "include_attachments": include_attachments,
            }
        )

    def _export(self, date_from=date(2023, 1, 1), date_to=date(2025, 12, 31), **kwargs):
        wizard = self._wizard(date_from, date_to, **kwargs)
        wizard.action_check()
        wizard.action_export()
        data = base64.b64decode(wizard.package)
        return wizard, data, ads_validator.read_package(data)

    @staticmethod
    def _slice(package, date_from, date_to):
        key = (f"{date_from:%Y%m%d}", f"{date_to:%Y%m%d}")
        return next(piece for piece in package.slices if piece.key == key)

    # ------------------------------------------------------------------
    # Independent computation of the balances, from the database
    # ------------------------------------------------------------------

    def _expected_balances(self, date_from, date_to, fiscal_year_start):
        """Beginning and ending balance by account code, computed line by line."""
        lines = self.env["account.move.line"].search(
            [
                ("company_id", "=", self.company.id),
                ("move_id.state", "=", "posted"),
                ("date", "<=", date_to),
            ]
        )
        unaffected = self.env["account.account"].search(
            [
                *self.env["account.account"]._check_company_domain(self.company),
                ("account_type", "=", "equity_unaffected"),
            ],
            limit=1,
        )
        beginning, ending = defaultdict(Decimal), defaultdict(Decimal)
        for line in lines:
            account = line.account_id
            if not account or account.account_type == "off_balance":
                continue
            amount = ads_format.to_decimal(line.debit - line.credit, 2)
            code = account.code
            if account.account_type in PROFIT_AND_LOSS:
                if line.date < fiscal_year_start:
                    beginning[unaffected.code] += amount
                    ending[unaffected.code] += amount
                    continue
            if line.date < date_from:
                beginning[code] += amount
            ending[code] += amount
        return beginning, ending
