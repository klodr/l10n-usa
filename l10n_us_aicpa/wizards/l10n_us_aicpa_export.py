# Copyright 2026 Altixia LLC
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import base64
import os
import tempfile

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

from ..tools import ads_builder, ads_validator

MAX_LISTED_ANOMALIES = 50


class L10nUsAicpaExport(models.TransientModel):
    _name = "l10n.us.aicpa.export"
    _description = "AICPA Audit Data Standards Export"

    company_id = fields.Many2one(
        "res.company",
        required=True,
        default=lambda self: self.env.company,
        domain=lambda self: [("id", "in", self.env.user.company_ids.ids)],
    )
    date_from = fields.Date(
        string="Start Date",
        required=True,
        default=lambda self: self._default_dates()[0],
    )
    date_to = fields.Date(
        string="End Date",
        required=True,
        default=lambda self: self._default_dates()[1],
    )
    include_attachments = fields.Boolean(
        string="Supporting Documents",
        default=True,
        help="Add the files attached to each entry, to its payment and to its "
        "bank statement line, with their SHA-256 fingerprint.",
    )
    state = fields.Selection(
        [("draft", "Draft"), ("checked", "Checked"), ("done", "Done")],
        default="draft",
        required=True,
    )
    entry_count = fields.Integer(string="Entries", readonly=True)
    line_count = fields.Integer(string="Lines", readonly=True)
    attachment_count = fields.Integer(string="Documents", readonly=True)
    attachment_size = fields.Integer(
        string="Size of the Documents (bytes)", readonly=True
    )
    attachment_size_display = fields.Char(
        string="Size of the Documents", compute="_compute_attachment_size_display"
    )
    slice_summary = fields.Text(string="Fiscal Years", readonly=True)
    package = fields.Binary(readonly=True, attachment=True)
    package_name = fields.Char(readonly=True)
    control_report = fields.Text(string="Control Totals", readonly=True)

    @api.model
    def _default_dates(self):
        company = self.env.company
        today = fields.Date.context_today(self)
        current = company.compute_fiscalyear_dates(today)
        previous = company.compute_fiscalyear_dates(
            fields.Date.subtract(current["date_from"], days=1)
        )
        return previous["date_from"], previous["date_to"]

    @api.depends("attachment_size")
    def _compute_attachment_size_display(self):
        for wizard in self:
            wizard.attachment_size_display = ads_builder.human_size(
                wizard.attachment_size
            )

    @api.onchange("company_id", "date_from", "date_to", "include_attachments")
    def _onchange_reset(self):
        self.state = "draft"
        self.package = False
        self.package_name = False
        self.control_report = False

    def write(self, vals):
        if {"company_id", "date_from", "date_to", "include_attachments"} & set(vals):
            vals = dict(
                vals,
                state="draft",
                package=False,
                package_name=False,
                control_report=False,
            )
        return super().write(vals)

    def _check_export_access(self):
        """Accounting administrator, export right and access to the company."""
        user = self.env.user
        if not (
            user.has_group("account.group_account_manager")
            and user.has_group("base.group_allow_export")
        ):
            raise AccessError(
                _(
                    "Exporting an Audit Data Standards package requires the "
                    "accounting administrator role and the export right."
                )
            )
        for wizard in self:
            if wizard.company_id not in user.company_ids:
                raise AccessError(
                    _(
                        "You do not have access to the company %s.",
                        wizard.company_id.name,
                    )
                )

    def _builder(self):
        self.ensure_one()
        if self.date_from > self.date_to:
            raise UserError(self._error_message("dates"))
        return ads_builder.AdsBuilder(
            self.env,
            self.company_id,
            self.date_from,
            self.date_to,
            include_attachments=self.include_attachments,
        )

    def _error_message(self, code):
        messages = {
            "dates": _("The start date must be on or before the end date."),
            "no_unaffected_account": _(
                'The company has no account of type "Current Year Earnings", needed '
                "to carry forward the results of previous fiscal years."
            ),
        }
        return messages[code]

    def _slice_summary(self, builder):
        lines = []
        for piece in builder.slices:
            values = {
                "start": piece.date_from,
                "end": piece.date_to,
                "year": piece.fiscal_year,
            }
            if piece.locked:
                lines.append(
                    _("%(start)s to %(end)s: fiscal year %(year)s, locked", **values)
                )
            else:
                lines.append(
                    _(
                        "%(start)s to %(end)s: fiscal year %(year)s, not locked "
                        "(entries may still change)",
                        **values,
                    )
                )
        return "\n".join(lines)

    def _reopen(self):
        return {
            "type": "ir.actions.act_window",
            "res_model": self._name,
            "res_id": self.id,
            "view_mode": "form",
            "target": "new",
            "name": _("Audit Data Standards (AICPA)"),
        }

    def action_check(self):
        self._check_export_access()
        builder = self._builder()
        counts = builder.check()
        self.write(
            {
                "entry_count": counts["entry_count"],
                "line_count": counts["line_count"],
                "attachment_count": counts["attachment_count"],
                "attachment_size": counts["attachment_size"],
                "slice_summary": self._slice_summary(builder),
            }
        )
        # written after the counters, as a change of option resets the state
        self.state = "checked"
        return self._reopen()

    def action_back(self):
        self.state = "draft"
        return self._reopen()

    def action_export(self):
        self._check_export_access()
        builder = self._builder()
        export_date = fields.Date.context_today(self)
        with tempfile.TemporaryDirectory(prefix="ads_") as tmp:
            folder = os.path.join(tmp, "package")
            os.mkdir(folder)
            try:
                builder.build(folder)
            except ads_builder.AdsError as error:
                raise UserError(self._error_message(error.code)) from error
            validation = ads_validator.validate(ads_validator.read_package(folder))
            if not validation.ok:
                raise UserError(self._anomaly_message(validation.anomalies))
            report = builder.control_totals(validation, export_date)
            with open(os.path.join(folder, "Control_Totals.txt"), "wb") as handle:
                handle.write(report.encode("utf-8"))
            zip_path = os.path.join(tmp, "package.zip")
            ads_builder.write_zip(folder, zip_path, self.date_to)
            with open(zip_path, "rb") as handle:
                data = handle.read()
        self.write(
            {
                "package": base64.b64encode(data),
                "package_name": ads_builder.package_file_name(
                    self.company_id, self.date_from, self.date_to
                ),
                "control_report": report,
            }
        )
        self.state = "done"
        return self._reopen()

    def _anomaly_message(self, anomalies):
        lines = [
            _(
                "The package was not produced: %s anomaly(ies) found by the "
                "validation tests of the standard.",
                len(anomalies),
            )
        ]
        for anomaly in anomalies[:MAX_LISTED_ANOMALIES]:
            where = " / ".join(part for part in (anomaly.slice, anomaly.ref) if part)
            lines.append(f"- [{anomaly.test}] {where}: {anomaly.message}")
        if len(anomalies) > MAX_LISTED_ANOMALIES:
            lines.append(_("… and %s more.", len(anomalies) - MAX_LISTED_ANOMALIES))
        return "\n".join(lines)
