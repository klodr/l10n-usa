# Copyright 2026 Altixia LLC
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from datetime import date

from odoo.exceptions import AccessError
from odoo.tests import new_test_user, tagged

from .common import AicpaExportCommon


@tagged("post_install", "-at_install")
class TestExportAccess(AicpaExportCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        companies = [(6, 0, [cls.company.id])]
        cls.user_full = new_test_user(
            cls.env,
            login="aicpa_full",
            groups="account.group_account_manager,base.group_allow_export",
            company_id=cls.company.id,
            company_ids=companies,
        )
        cls.user_no_export = new_test_user(
            cls.env,
            login="aicpa_no_export",
            groups="account.group_account_manager",
            company_id=cls.company.id,
            company_ids=companies,
        )
        cls.user_not_admin = new_test_user(
            cls.env,
            login="aicpa_not_admin",
            groups="account.group_account_user,base.group_allow_export",
            company_id=cls.company.id,
            company_ids=companies,
        )
        cls.menu = cls.env.ref("l10n_us_aicpa.l10n_us_aicpa_export_menu")

    def _menu_visible(self, user):
        return (
            self.menu.id in self.env["ir.ui.menu"].with_user(user)._visible_menu_ids()
        )

    def test_menu_needs_both_rights(self):
        self.assertTrue(self._menu_visible(self.user_full))
        self.assertFalse(self._menu_visible(self.user_no_export))
        self.assertFalse(self._menu_visible(self.user_not_admin))

    def test_export_with_both_rights(self):
        wizard = self._wizard(date(2023, 1, 1), date(2023, 12, 31), user=self.user_full)
        wizard.action_check()
        wizard.action_export()
        self.assertTrue(wizard.package)

    def test_refused_without_export_right(self):
        with self.assertRaises(AccessError):
            self._wizard(date(2023, 1, 1), date(2023, 12, 31), user=self.user_no_export)

    def test_refused_without_admin_role(self):
        wizard = self._wizard(
            date(2023, 1, 1), date(2023, 12, 31), user=self.user_not_admin
        )
        with self.assertRaises(AccessError):
            wizard.action_check()
        with self.assertRaises(AccessError):
            wizard.action_export()

    def test_refused_for_another_company(self):
        company_2 = self.company_data_2["company"]
        wizard = self._wizard(date(2023, 1, 1), date(2023, 12, 31), user=self.user_full)
        wizard.sudo().company_id = company_2
        with self.assertRaises(AccessError):
            wizard.action_export()
