# Copyright 2026 Altixia LLC
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Layout of an AICPA Audit Data Standards package (General Ledger Standard, 2015).

This module has no dependency on Odoo, so that a reader of a package (the import
module, or a script) can use it on its own.

Every file carries all the columns of the standard, level 1 and level 2, in the
order of the standard. ``GL_Detail`` adds two columns after them for the
counterparty of the line.
"""

from decimal import ROUND_HALF_UP, Decimal

DELIMITER = "|"
EOL = "\r\n"
ENCODING = "utf-8"

SEGMENTS = ["Segment01", "Segment02", "Segment03", "Segment04", "Segment05"]

GL_DETAIL_STANDARD_FIELDS = [
    "Journal_ID",
    "Journal_ID_Line_Number",
    "JE_Header_Description",
    "JE_Line_Description",
    "Source",
    "Business_Unit_Code",
    "Effective_Date",
    "Fiscal_Year",
    "Period",
    "GL_Account_Number",
    "Amount",
    "Amount_Credit_Debit_Indicator",
    "Amount_Currency",
    "Entered_By",
    "Entered_Date",
    "Entered_Time",
    "Approved_By",
    "Approved_Date",
    "Last_Modified_By",
    "Last_Modified_Date",
    "Reporting_Amount",
    "Reporting_Amount_Currency",
    "Local_Amount",
    "Local_Amount_Currency",
    "Reversal_Indicator",
    "Reversal_Journal_ID",
    *SEGMENTS,
]
GL_DETAIL_ADDED_FIELDS = ["Counterparty_ID", "Counterparty_Name"]
GL_DETAIL_FIELDS = GL_DETAIL_STANDARD_FIELDS + GL_DETAIL_ADDED_FIELDS

TRIAL_BALANCE_FIELDS = [
    "GL_Account_Number",
    "Business_Unit_Code",
    "Balance_AsOf_Date",
    "Fiscal_Year",
    "Period",
    "Amount_Beginning",
    "Amount_Beginning_Reporting",
    "Amount_Beginning_Local",
    "Amount_Currency",
    "Amount_Reporting_Currency",
    "Amount_Local_Currency",
    "Amount_Ending",
    "Amount_Ending_Reporting",
    "Amount_Ending_Local",
    *SEGMENTS,
]

CHART_OF_ACCOUNTS_FIELDS = [
    "GL_Account_Number",
    "GL_Account_Name",
    "Account_Type",
    "Account_Subtype",
    "FS_Caption",
    "GL_Account_Description",
    "Business_Unit_Code",
    "Parent_GL_Account_Number",
    *SEGMENTS,
]

SOURCE_LISTING_FIELDS = [
    "Source",
    "Source_Description",
    "ERP_Subledger_Module",
    "System_Manual_Identifier",
    "Business_Process_Major",
    "Business_Process_Minor",
]

SUPPORTING_DOCUMENTS_FIELDS = ["Journal_ID", "File_Name", "SHA256"]

# Level 1 (required) fields. Only Reversal_Indicator may be empty.
GL_DETAIL_LEVEL1 = [
    "Journal_ID",
    "Journal_ID_Line_Number",
    "JE_Header_Description",
    "JE_Line_Description",
    "Source",
    "Business_Unit_Code",
    "Effective_Date",
    "Fiscal_Year",
    "Period",
    "GL_Account_Number",
    "Amount",
    "Amount_Credit_Debit_Indicator",
    "Amount_Currency",
    "Entered_By",
    "Entered_Date",
    "Reversal_Indicator",
]
TRIAL_BALANCE_LEVEL1 = [
    "GL_Account_Number",
    "Business_Unit_Code",
    "Balance_AsOf_Date",
    "Fiscal_Year",
    "Period",
    "Amount_Beginning",
    "Amount_Currency",
    "Amount_Ending",
]
CHART_OF_ACCOUNTS_LEVEL1 = [
    "GL_Account_Number",
    "GL_Account_Name",
    "Account_Type",
    "Account_Subtype",
    "FS_Caption",
    "Business_Unit_Code",
]
SOURCE_LISTING_LEVEL1 = ["Source", "Source_Description"]
MAY_BE_EMPTY = {"Reversal_Indicator"}

# Recommended maximum lengths of the standard (TEXT fields).
MAX_LENGTH = {
    "Journal_ID": 100,
    "Journal_ID_Line_Number": 100,
    "JE_Header_Description": 256,
    "JE_Line_Description": 256,
    "Source": 25,
    "Business_Unit_Code": 25,
    "Fiscal_Year": 4,
    "Period": 10,
    "GL_Account_Number": 100,
    "Amount_Credit_Debit_Indicator": 1,
    "Amount_Currency": 3,
    "Entered_By": 25,
    "Local_Amount_Currency": 3,
    "Reversal_Indicator": 1,
    "Reversal_Journal_ID": 100,
    "Counterparty_ID": 100,
    "Counterparty_Name": 100,
    "GL_Account_Name": 100,
    "Account_Type": 25,
    "Account_Subtype": 25,
    "FS_Caption": 100,
    "GL_Account_Description": 256,
    "Parent_GL_Account_Number": 100,
    "Source_Description": 100,
    "ERP_Subledger_Module": 100,
    "File_Name": 256,
    "SHA256": 64,
}

CHART_OF_ACCOUNTS_FILE = "Chart_Of_Accounts.txt"
SOURCE_LISTING_FILE = "Source_Listing.txt"
CONTROL_TOTALS_FILE = "Control_Totals.txt"
SUPPORTING_DOCUMENTS_LISTING_FILE = "Supporting_Documents_Listing.txt"
SUPPORTING_DOCUMENTS_DIR = "Supporting_Documents"

ACCOUNT_TYPES = ("Assets", "Liabilities", "Equity", "Revenue", "Expenses")


def gl_detail_file_name(date_from, date_to):
    return f"GL_Detail_{date_from:%Y%m%d}_{date_to:%Y%m%d}.txt"


def trial_balance_file_name(date_from, date_to):
    return f"Trial_Balance_{date_from:%Y%m%d}_{date_to:%Y%m%d}.txt"


class TextCleaner:
    """Make a value safe for one field, and count what had to change.

    The delimiter becomes a broken bar, line breaks and tabs become a space,
    repeated spaces are collapsed, and the value is cut to the length of its
    field.
    """

    def __init__(self):
        self.modified = 0
        self.truncated = 0

    def clean(self, value, field):
        if value is None or value is False:
            return ""
        text = str(value)
        cleaned = text.replace(DELIMITER, "¦")
        for char in ("\r\n", "\r", "\n", "\t", "\v", "\f"):
            cleaned = cleaned.replace(char, " ")
        cleaned = " ".join(cleaned.split())
        if cleaned != text:
            self.modified += 1
        limit = MAX_LENGTH.get(field)
        if limit and len(cleaned) > limit:
            cleaned = cleaned[:limit].rstrip()
            self.truncated += 1
        return cleaned


def format_date(value):
    """Return ``YYYY-MM-DD`` for a date, or an empty string."""
    if not value:
        return ""
    return value.strftime("%Y-%m-%d")


def to_decimal(value, digits):
    """Round a number to ``digits`` decimals, half up, as a Decimal."""
    quantum = Decimal(1).scaleb(-digits)
    result = Decimal(str(value or 0)).quantize(quantum, rounding=ROUND_HALF_UP)
    if result == 0:
        result = abs(result)
    return result


def format_amount(value, digits):
    """Point as decimal mark, ``digits`` decimals, no thousands separator."""
    return f"{to_decimal(value, digits):f}"


def format_row(fields, values):
    """Return one line of a file: ``values`` is a dict keyed by field name."""
    return DELIMITER.join(values.get(field, "") for field in fields) + EOL


def write_table(fileobj, fields, rows):
    """Write a header and rows to a binary file object, UTF-8 without BOM."""
    fileobj.write((DELIMITER.join(fields) + EOL).encode(ENCODING))
    for row in rows:
        fileobj.write(format_row(fields, row).encode(ENCODING))
