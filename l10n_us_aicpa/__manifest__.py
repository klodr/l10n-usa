# Copyright 2026 Altixia LLC
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

{
    "name": "AICPA Audit Data Standards Export",
    "version": "18.0.1.0.0",
    "category": "Localization",
    "license": "AGPL-3",
    "summary": "General ledger for the CPA, in the AICPA Audit Data Standards",
    "author": "Altixia LLC,Odoo Community Association (OCA)",
    "maintainers": ["klodr"],
    "website": "https://github.com/OCA/l10n-usa",
    "depends": ["account"],
    "data": [
        "security/ir.model.access.csv",
        "wizards/l10n_us_aicpa_export_views.xml",
    ],
    "installable": True,
}
