# Copyright 2026 Altixia LLC
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo.tests import tagged

from .common import AicpaExportCommon


@tagged("post_install", "-at_install")
class TestExportDeterminism(AicpaExportCommon):
    def test_two_exports_are_identical(self):
        _wizard_1, data_1, package_1 = self._export()
        _wizard_2, data_2, package_2 = self._export()
        self.assertEqual(sorted(package_1.files), sorted(package_2.files))
        for name, content in package_1.files.items():
            self.assertEqual(content, package_2.files[name], name)
        self.assertEqual(data_1, data_2)
