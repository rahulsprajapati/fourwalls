# Fourwalls: design

Status: approved. All six stages are built.

## Purpose

One private, trustworthy picture of a family's money: what came in, what was spent, what was invested, and what tax is coming. It is used to monitor finances and plan investments. It may be open-sourced later.

**Success:** a month of statements from every account imports in a few minutes, balances reconcile, and the spending, investing and advance tax figures can be traced back to individual transactions.

**Failure, even if everything runs:** wrong totals shown with confidence, transfers counted as spending, or financial data leaving the user's control.

**Not included:** paying bills or tax, placing trades, investment advice, filing returns, GST returns, connecting to bank accounts.

## Approaches considered

| Approach | For | Against |
|---|---|---|
| **One Python app with a desktop window and a local network web page (recommended)** | One codebase. Every device uses the same screens. Processing stays on one Mac. Best PDF table reading. | iPhone gets a home-screen web app, not an App Store app. |
| Separate server, desktop client and iPhone client | Most native feel | Three apps to build and maintain, plus an Apple developer account. Same features. |
| Native Mac app only | Best Mac feel | No access from other devices; weaker PDF tools |

A native iPhone app can be added later against the same server without a redesign.

## How it runs

- **Fourwalls.app** opens a normal Mac window. A background service starts at login so reminders and network access work with the window closed.
- **Network access is off by default.** Once turned on, a new device opens the address shown (or scans a QR code) and enters a one-time pairing code. The code expires after 5 minutes or 5 wrong tries. Paired devices are listed and can be removed.
- Network traffic is encrypted with a certificate made on the Mac. Each device has to trust it once.
- Access works only on the Wi-Fi networks the user has approved, and switches off on any other. A cafe or guest network looks the same as home by address alone, so the network itself is checked. Nothing is exposed to the internet.
- Files uploaded from another device are processed on the Mac.
- If the Mac is asleep or off, other devices cannot connect, and reminders are sent when it wakes.

## Data and privacy

- An encrypted database lives in `fourwalls/data/`, which is excluded from git. The passphrase is kept in the Mac's Keychain so background reminders work. **A lost passphrase cannot be recovered.**
- Original files are not kept after import. The extracted rows are kept, so totals can be traced to their source.
- No analytics, no cloud AI, nothing loaded from the internet. Outgoing internet connections happen only if email is turned on.
- Development uses the made-up files in `samples/` only.

## Import

1. Accept CSV, XLS, XLSX and PDF. Identify the real type from content, because some banks give text files an `.xls` name.
2. Ask for a password if the file needs one, with the option to save it in the Keychain.
3. Match a known layout. If none matches, show the columns, ask the user to match them once, and remember the answer. For a PDF, show the pages and let the user drag over each column and detail. Positions and the table heading are stored in the encrypted database, never the PDF.
4. Read scanned PDFs with the Mac's built-in text recognition. These always go to review.
5. Check the arithmetic. Bank: opening + credits - debits = closing. Card: previous dues - payments + purchases + charges = total due. A mismatch is flagged and stays out of totals until the user accepts it.
6. Skip rows already imported from an overlapping statement. Two identical purchases within one statement are both kept.
7. Show a preview before saving. Any import can be undone.

First layouts: HDFC, Kotak, SBI and ICICI bank accounts and cards; BOB OneCard; Scapia (Visa and RuPay in one bill); Deel transactions; mutual fund CAS; Zerodha holdings and tradebook (stocks and Coin mutual funds).

## Bank messages (optional, off by default)

Reads bank SMS from the Messages app on this Mac, so spending appears before the statement arrives.

**Access**
- Bank SMS must already appear in Messages on this Mac, through iPhone text message forwarding or Messages in iCloud.
- macOS requires Full Disk Access, which covers far more than messages. Only a small separate reader gets it; the main app and the network page never do. The reader has no network access and opens the message store read-only.
- It hands over only messages whose sender matches the user's approved bank senders. Personal chats are never passed to the app. OTP messages are dropped and never stored.
- Saved per message: sender, time, amount, currency, account ending, merchant, reference, and the text of that bank message so a flag can be checked. It sits in the encrypted database.
- Nothing is ever sent, edited or deleted in Messages.
- Only this Mac user's messages are visible. Other family members' accounts rely on statements.

**Matching.** A message and a statement row become one transaction, never two.
1. Same account and same reference number.
2. Otherwise same account, direction and amount, within 3 days (7 for cards), with a similar merchant. For foreign spending, compare the original currency.
3. If more than one row fits, ask the user. Never guess.

**The statement always wins** on amount, date and description. The message's version is kept so the difference can be seen.

| Situation | Result |
|---|---|
| Message, statement for that period not imported | **Pending.** Shown in spending, marked as not confirmed, left out of tax |
| Both agree | **Confirmed** |
| Amount, direction or account differs | **Flagged.** Statement value used |
| Message, but the imported statement has no entry | **Flagged** and removed from totals. May be declined, reversed or not yet posted; checked again with the next statement |
| Statement entry with no message, above the bank's alert limit | **Noted,** not an alarm: messages can be missed |
| Statement entry with no message, at or below the limit | Nothing. The bank may not send one |
| Statement arithmetic does not add up | **Flagged** as an import problem before any matching |
| Bank-like text from an unapproved sender | Never counted; possible scam warning |

- The alert limit is set per bank and by date. From January 2027 banks may skip SMS for payments of Rs 500 or less.
- A correct-looking sender name does not prove a message is genuine, so a message alone never marks a bill paid or affects tax.
- Flags are collected on one **Needs attention** page. Each can be accepted, linked by hand or dismissed with a note.
- Card bill messages can create a due reminder before the statement is imported. Bank messages the app does not understand are listed for review, not guessed.

## People, accounts and businesses

- A person has many accounts. A business belongs to a person, so "Mehta Digital Services" sits under Rohan.
- Exact name matches are grouped. Similar names ("Rohan Mehta", "Mr. Rohan K Mehta") are suggested, never merged automatically. Merges can be undone.
- **An HUF is its own taxpayer**, with its own PAN, accounts, income and tax. "Rohan Mehta HUF" is linked to the family but never merged into Rohan, even though the names are similar.
- Money between a person and their HUF is excluded from spending but flagged, because gifts to an HUF have tax effects.
- Views: whole family, one person, one HUF, or one business.

## Transactions

Each transaction has a **kind** and a **use**.

- **Kind:** income, expense, transfer, investment, charge, tax, refund.
- **Use:** personal, business, or split by percentage (for example 40% of an internet bill).
- Transactions from a current account are suggested as business. Suggestions show their reason and need confirmation before affecting tax.
- Corrections can be saved as a rule ("always treat Example Cloud Hosting as business").
- Card bill payments and transfers between the family's accounts are matched and excluded from spending. Owner transfers from a business account are not expenses.
- Refunds reduce the spending of their category.

## Cash

Cash has its own section. Each person, business and HUF has a cash wallet that works like an account.

- **An ATM withdrawal is a transfer into the wallet, not spending.** The spending is what the cash was used for, so nothing counts twice. ATM fees are charges.
- Withdrawals are recognised from statements and bank messages, and can be marked by hand. If a withdrawal was for someone else, it can be moved to their wallet.
- **Monthly table:** cash withdrawn from each account, by month, with an optional monthly limit that raises a flag.
- **Manual entry:** date, amount, what for, category, who paid, personal or business, note, and an optional receipt photo (kept in the encrypted database).
- Cash received (gift, cash income, refund) and cash deposited back into a bank are recorded too. A deposit matches its bank entry as a transfer.
- **Cash not accounted for** = opening cash + withdrawn + received - spent - deposited. It is shown as its own line, never hidden in spending or savings. At month end the user can enter the cash in hand, and mark the rest as "untracked spending".
- A wallet cannot silently go below zero. That is flagged, because an entry is missing.

**Tax**
- Every cash expense has an **Include in tax** switch, off by default. It is available only for business use. Personal cash spending never reduces tax, and withdrawing cash is not an expense.
- An included expense counts only under the actual profit method, and shows whether a receipt is attached.
- Cash business payments above Rs 10,000 to one person in one day are flagged and left out of the estimate, because they are normally not deductible. Splitting a payment within a day does not avoid this, so the day's total is checked. Exceptions exist and can be confirmed by the user after asking a CA.
- Cash business income is always included in tax, and counts towards the 5% cash limit for the higher presumptive thresholds.

## Family overview

The Mac's owner is the **admin** and sees everything on one page:

```
All family | December 2026                       [person v] [account v]
Money in 5,20,000   Spent 1,64,000   Invested 21,000   Left 3,35,000
Needs attention: 3   Cash not accounted for: 2,400   Cards due: 25,764

Person / entity     In        Spent     Invested   ATM cash   Balance
Rohan             ...
  HDFC savings    ...
  Business        ...
Rohan HUF         ...
Kavya             ...
```

- Every figure opens the transactions behind it.
- Cash flow by month for the family, a person or an account: opening balance, in, out, closing balance.
- Transfers inside the family show on each account but cancel out in family totals.
- Missing statements are listed ("Kotak card: November not imported"), so incomplete totals are obvious.

**Who sees what:** each paired device is set as admin or as one person. A person's device sees only that person's accounts and cash, and can upload statements and add cash expenses. Only the admin sees the overview, HUF, business and tax pages, and manages devices, backup and settings.

## What it shows

- Spending by day, week, month and year, by person, account, category and personal/business.
- Charges: bank fees, card fees, interest, GST on fees.
- Foreign spending: original currency and amount, effective rate, markup, GST on markup, TCS (which is a tax credit, not a cost).
- Deel income: USD invoice, Deel fee, USD withdrawn, bank rate, remittance charges, INR received, and total conversion cost.
- Share of income that was spent, invested and left over. Spent + invested + left over = 100% of income. Income here is after tax and business expenses.

## Reminders

- Card dues 7, 3 and 1 days before; advance tax 15, 7 and 1 days before.
- **Mac notifications on by default.**
- **Email off by default.** Uses the user's own SMTP account, with a test button. The password is kept in the Keychain. Amounts are left out unless turned on.
- A due is cleared when a matching payment is imported, or marked paid by hand.

## Investments

- Import holdings, mutual fund CAS and SIPs. Detect SIPs from bank debits and match them to fund purchases so they count once.
- Show invested vs spent, SIP calendar, allocation, and gain or loss.
- Digital gold SIPs, such as Tickertape, have no statement export, so the app detects the bank debit and the user enters the grams bought.
- Prices come from imported files; there are no live prices, since fetching them would reveal holdings.

## Tax

One set of rules per tax year, stored separately from the code with its official source. The first is 2026-27 (Income-tax Act, 2025). All results are labelled estimates.

### Proprietor
- **Actual profit method:** business receipts minus confirmed business expenses.
- **Presumptive method:** 50% of receipts for a specified profession within the limit (Rs 50 lakh, or Rs 75 lakh when cash receipts are at most 5%). No other business expense can be deducted, including salaries.
- Both are shown side by side. The user confirms eligibility; the app does not decide it. Warn that leaving presumptive can bar it for five years.
- Income is booked at the invoice's INR value; the exact conversion rule is to be confirmed with a CA.

### Salaries the business pays
- An employee has a name, monthly gross salary, TDS, and whether they are a relative.
- The deduction is **gross salary**: net pay plus TDS paid to the government. The TDS payment is not deducted a second time.
- Money moved to the proprietor's own accounts is never salary.
- Salary to a relative is flagged: it must be reasonable for real work. Salary to a spouse without technical or professional qualifications may be taxed as the proprietor's own income.
- Reminder for monthly TDS deposit.

### Payments to an HUF
- An HUF cannot be an employee. A payment to one labelled salary is flagged and recorded as fees for services, not salary.
- It counts as a business expense only after the user confirms there is real work and an invoice or agreement.
- TDS on fees follows different rules from salary TDS. Exact thresholds are to be confirmed.

### An HUF in the family
- Taxed separately, with its own advance tax. No Rs 12 lakh rebate; no salary standard deduction.
- Income described as salary is flagged. Pay for a member's personal work is normally that member's income, not the HUF's. The user chooses who it belongs to after asking a CA, and the app can show both results.

### Salaried person
- Gross salary, TDS and employer PF from a payslip or manual entry, because the bank shows only net pay.

### Other income
- Capital gains and dividends are taxed under their own rules. Holding periods differ: listed shares 12 months, digital gold 24 months. Gifts from parents are recorded but not taxed. Interest is taxable.

### Advance tax
- Tax for the year, less TDS and TCS, less advance tax already paid. Applies from Rs 10,000.
- 15% by 15 June, 45% by 15 September, 75% by 15 December, 100% by 15 March. Presumptive: everything by 15 March.
- Estimate for the rest of the year uses recent monthly averages and is editable. Capital gains and gifts are not projected.
- Shows each instalment due, paid, short, and estimated interest, plus whether forecast cash covers the next one.

### Old regime deductions (optional, off by default)
- 80C, 80D and similar. Available per person, only when that person is compared under the old regime. That includes business owners, not only salaried people.
- For business income, warn that returning to the new regime is possible only once.

### Confirmed from official text on 28 December 2026
Read at incometaxindia.gov.in: sections 36, 58, 62, 76, 111, 156, 196, 197, 198, 202, 404, 408, 424, 425 and the First Schedule of the Finance Act, 2026. Results: the 50% method is only for individuals and firms, so not for an HUF; the five-year bar applies to the 6%/8% business method, not to professions; the profession list includes information technology and technical consultancy; the rebate does not cover tax on gains; interest on late instalments is 3%, 3%, 3% and 1%, with none if 12% and 36% were paid by June and September. TDS on fees and salary-to-relative rules are shown as reminders only.

### Original list of points to confirm
Surcharge and marginal relief, interest exceptions, the specified profession list, salary-to-relative sections, TDS on fees, the cash payment limit, HUF eligibility for presumptive tax, and gold rules. Automated reading of the official site was refused, so these will be checked in a browser.

## Backup and moving to another Mac

- One encrypted file holds everything. It is encrypted before it leaves the app, so Google sees only unreadable data.
- The user picks a folder. Choosing one inside Google Drive for desktop uploads it with no Google sign-in inside Fourwalls. iCloud Drive or an external disk works the same way.
- Manual or daily, keeping the last 10. The live database is never placed in a synced folder, which could corrupt it.
- Restore: install Fourwalls, choose the file, enter the passphrase. The restore is checked before it replaces anything, and existing data is saved first.
- Email passwords are not included and must be entered again.

## Other features

- Recurring payments and subscriptions, including price rises.
- Alerts for unusual amounts and possible duplicate charges.
- Budgets by category, and goals with a monthly amount needed.
- Net worth: accounts and investments minus card dues and loans.
- Capital gains harvesting: shows unused long-term exemption (Rs 1.25 lakh) as information, not advice.
- Year-end export for a CA: income, business expenses, TDS, advance tax and capital gains in Excel.

## Build order

1. Import, people, spending, business use, charges, foreign currency, cash, family overview, encrypted backup and restore
2. Desktop window, network access, pairing and per-person access, card dues, notifications, email
3. Bank messages and statement matching
4. Investments, SIPs, net worth
5. Tax: proprietor, salaried, advance tax, optional deductions
6. Recurring payments, alerts, budgets, goals, harvesting, CA export

Each stage is tested and usable before the next begins.

## Testing

- Every sample file has a known correct result. Tests cover reading, reconciliation, duplicates, transfers and name matching.
- `16_bank_messages.csv` lists the expected result for every message. Tests also confirm that OTPs and personal messages never reach the database.
- Tax tests use worked examples with exact expected figures, including values on slab and rebate boundaries.
- Backup is tested by restoring into an empty install and comparing every record.
- Network tests confirm that an unpaired device gets nothing, and that a person's device cannot reach anyone else's data.
- Cash tests confirm that a withdrawal followed by a cash expense counts as spending once, and check the Rs 10,000 rule just below, at and above the limit.

## Builder's choices

Python 3.12+ installed with uv, FastAPI, server-rendered pages, pdfplumber and openpyxl, SQLite with SQLCipher, pywebview for the Mac window. If a dependable SQLCipher build is not available for this Mac, stop and raise it rather than store data unencrypted.

## Look

Inspired by Spider-Man: red and blue, web line patterns and matching icons. All artwork is original. No Marvel logos, names or images are used, so the project can be open-sourced.
