This module exports the general ledger of a company in the format of the AICPA
Audit Data Standards (General Ledger Standard, 2015), for the CPA or the auditor.

For a company and a period, the package (one zip file) holds:

- for each fiscal year of the period, the general ledger (`GL_Detail`) and the
  trial balance (`Trial_Balance`);
- the chart of accounts (`Chart_Of_Accounts.txt`) and the list of journals
  (`Source_Listing.txt`);
- the control totals, in a readable file (`Control_Totals.txt`);
- optionally, the files attached to each entry, to its payment and to its bank
  statement line, with their SHA-256 fingerprint
  (`Supporting_Documents_Listing.txt` and `Supporting_Documents/`).

Each file carries all the columns of the standard, in its order. The general
ledger adds two columns after them, `Counterparty_ID` and `Counterparty_Name`,
for the customer or vendor of the line, as the standard allows by agreement
between the company and the auditor.

The export reads only posted entries and changes no accounting record: it only
keeps the package and its control totals on the export wizard, for the
download. Before handing the package, it applies the validation tests of the
standard to the files it has just written, and produces nothing if one of them
fails.
