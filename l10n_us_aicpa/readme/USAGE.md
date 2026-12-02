The menu *Accounting > Reporting > Audit Data Standards (AICPA)* is shown only
to users who have both the accounting administrator role and the export right
(*Access to export feature*). The export is refused to anyone else, even when
called directly.

1. Choose the company, the start and end dates (by default, the last complete
   fiscal year) and whether to add the supporting documents.
2. Click *Check*: the number of entries, lines and documents, the size of the
   documents and the fiscal years of the period are shown, with their lock
   state.
3. Click *Export*: the package is produced, checked, and offered for download,
   with its control totals.

The period is split by fiscal year, following the fiscal year settings of the
company. A fiscal year that is not locked is flagged in the control totals, as
its entries may still change.

The package is written in the temporary folder of the server (the `TMPDIR`
environment variable, by default `/tmp`) before it is kept for the download. It
needs there about the size of the package (its tables and its supporting
documents), plus the size of its largest document. The export checks the free
space first and says so when it is too small. The supporting documents are read one at a time, so that they take in memory
about the size of the largest one. The validation of the package, before the
download, still reads every line of the general ledger in memory, about 2 KB a
line (some 40 MB for 20,000 lines): a very large ledger may need to be exported
by shorter periods.
