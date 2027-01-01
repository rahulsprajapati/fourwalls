# Fourwalls

Private family finance for India. It reads bank and card statements on your own Mac and shows what came in, what was spent and what is left. Nothing is uploaded anywhere.

**All six stages are built:** importing, people, spending, business use, charges, foreign currency, cash, family overview, backup and restore; a Mac window, card due reminders, email, use from phones at home, bank messages, investments, SIPs, net worth and tax estimates.

## Start

You need macOS and [uv](https://docs.astral.sh/uv/).

```bash
uv run python -m fourwalls
```

A window opens. The first time, choose a passphrase and write it down: it cannot be recovered.

To get an app you can double-click, run this once. It makes `Fourwalls.app` in this folder, and you can move it to Applications. Make it again if you move this folder.

```bash
uv run python -m fourwalls --make-app
```

After updating the code, choose "Restart now" in Settings. It also restarts the copy that runs in the background. "Close Fourwalls" stops both, and "Delete all data" removes everything except your backup files.

Use `--browser` to open in your browser instead, or `--serve` to run with no window.

## Investments and net worth

Import these the same way as bank statements:

- Zerodha holdings (Kite CSV or Console Excel) for what you own and its value.
- Zerodha tradebook, all years, for gains and how long you held each share.
- Detailed mutual fund statement (CAMS or KFintech PDF) for funds held outside Zerodha.

Values are as of each file's date. Fourwalls does not look up share or fund prices online. Only the button "Get today's rate from Tickertape" goes online: it asks Tickertape for the selling rate of gold, with nothing about you in the request. Gold and silver ETFs from Zerodha are shown with stocks but taxed by their own rules. SafeGold statements, one for each year, add digital gold (also from Tickertape) and coins delivered from it. Type in the price of a gram, and the grams for other gold apps. Add PPF, EPF, deposits, property and loans by hand on the Net worth page.

## Tax

The Tax page works out each person's and HUF's income tax for April 2026 to March 2027, and how much advance tax to pay by each date. A business is taxed with its owner.

1. Confirm business costs on the Business page. It lists the usual kinds, such as internet, phone, software and office rent, with the payments that look like each. Give the share that was for work. For a kind it did not find, type who you paid and choose the payments. Only confirmed ones count.
2. On the Tax page, enter yearly salary before tax and the TDS on it, because the bank shows only net pay.
3. Say which income tax payments were advance tax for this year. On "Salaries and TDS", mark what you paid each employee, and divide a TDS payment between them.
4. Add anything no statement shows, such as TDS on fees, old losses or property gains.

The rules are in `fourwalls/tax.py`, one entry per year, with the sections they come from. A new year needs a new entry.

## Bank messages

Off by default. Fourwalls can read bank SMS from the Messages app on this Mac, so spending shows before the statement arrives. The statement always wins, and differences are flagged.

1. On the iPhone, turn on text message forwarding to this Mac, so bank SMS appear in Messages.
2. In Fourwalls, open "Bank messages" and build the reader. This needs Apple's Command Line Tools (`xcode-select --install`).
3. In System Settings, give Full Disk Access to `Fourwalls Messages.app` only. Never give it to Python, Terminal or Fourwalls.
4. Tick the sender names you have seen on real messages from your banks.

The reader's whole code is `fourwalls/reader/main.swift`. It has no network access, cannot write files, and passes on only messages from business senders you chose. One-time passwords and personal chats are left out. To stop, turn it off in Fourwalls and remove the access in System Settings.

## Category suggestions

Payments that no rule recognises are left in "Other". Open Transactions and choose "Suggest categories". Fourwalls first looks at how you sorted similar payments, then asks the AI model built into macOS. Nothing is saved until you tick it, and what you save is used for the next suggestions.

This needs macOS 26 or later with Apple Intelligence turned on, and Apple's Command Line Tools. The model runs on this Mac: `fourwalls/reader/suggest.swift` uses only the on-device model and is started with its network access blocked. It gets the name of the payee and a few of your similar past choices, never amounts, dates or account numbers. It never adds up money.

## Home

Home tells you in plain words what the last finished month brought in, what was spent and what you kept, and whether that is more or less than usual. Below that are the biggest kinds of spending, what to pay soon, and up to three things to do next. The menu has five entries; everything else is under "More", with a line on what each page is for.

## A usual month

"Month in detail" shows what an average month brings in, where it goes and what is left, for the family or one person. It uses up to twelve finished months that have statements for every account. Large payments made only once are listed separately, so a new laptop does not look like a monthly habit.

## Loans

On the Loans page you say what each loan is for: a home, business or something else. Fourwalls then recognises its EMIs by the words in the bank text. For each financial year, type the interest and principal from the bank's loan certificate. Only the interest on a business loan counts as a business cost. Loan money you receive is not counted as income.

## Hide amounts

"Hide amounts" in the menu turns every amount into a percentage, for example of what was earned in that month. The top of each page says what 100% is. Account numbers, units and foreign amounts become dots. So does everything on the Tax page, because tax rates are public and a percentage would give the income away. Names, dates and descriptions stay. Each device has its own switch, and it stays on until you turn it off.

It protects against people who see your screen, not against someone who can use the device: a box you click into shows its number, and receipts and the Excel file are unchanged. Anyone who knows one real amount can work out the others.

## Ask

Open "Ask" and type a question such as "How much did we spend on food last month?". The AI model built into macOS picks the topic and the category from a fixed list, on this Mac, with network access blocked. It sees only your question, never your transactions. Fourwalls reads the names and dates itself and does the sums, so the AI cannot invent a figure.

The AI misunderstands about one question in four, so each answer says what it covers, and you can correct the topic, period, person or category below it. It answers for one month, one year or all time, and gives no advice. Without Apple Intelligence you can still choose the topic yourself.

## Phones and other devices

Off by default. In Fourwalls, open "Phones and devices", approve your home network and make a code for each device. A device can see everything, or only one person's accounts and cash.

- Access works only on networks you approved, and stops on any other or while a VPN is on.
- Traffic is encrypted with a certificate made on your Mac. The browser warns about it the first time; compare the fingerprint shown in Fourwalls.
- Backup, settings and device management open only on the Mac.
- macOS may ask whether Python can accept incoming connections. Allow it only if you use this.

## Try it with made-up data

The files in `samples/` are invented. Keep them away from your real data by using another folder:

```bash
uv run python -m fourwalls --data demo-data/mine --port 8490
```

The password of `07_sbi_credit_card.pdf` is `sample123`.

## Where your data is

- Everything is in `data/fourwalls.db`, encrypted with your passphrase (SQLCipher).
- Statement files are read in memory and not kept. Receipts you attach are kept inside the encrypted database.
- The passphrase and statement passwords can be remembered in the macOS Keychain.
- The app listens on this computer only, unless you turn on access for other devices. It makes no internet connections, unless you turn on email reminders or press the button for the gold rate.
- Backups are one encrypted file, written to a folder you choose.

To change the passphrase, open Settings. Older backups still open only with the old one, so make a new backup afterwards.

## Tests

```bash
uv run pytest -q -n 6
```

## Plan and alerts

- **Plan** shows recurring payments with their next date and price rises, monthly budgets, and goals with the amount needed each month.
- Answer questions right in **To do** or on Home: whether a payment is a loan, what a payee is, or whether it was for work. What you say a payee is, is used for later payments too, and can be removed under Work expenses, "Your rules". "Not sure" stops the question.
- Payments are shown with a clear name, such as "City Cafe". The bank's own text is on the payment's page, and search still uses it.
- **To do** also flags price rises, possible double charges, unusually large payments and budgets that were passed. Alerts cover the last 90 days.
- **Tax** shows how much of the yearly tax-free long-term gain is left, and saves an Excel file for your CA. That file is not encrypted.

## Limits

- A payment counts as recurring only when it repeats at even gaps: monthly, quarterly or yearly. Bank messages are not used for this until their statement is imported.

- Drop all your files at once. A statement is added without a question when it adds up, is not a scan, and its bank, last digits and name match an account you already have. You are asked about the others one at a time, and each answer or password is used for the files that follow. "Undo" on the summary takes the whole upload back.
- To correct a saved import, choose Fix or Recheck next to it in Import. You can change, add or remove rows and balances, and Fourwalls checks it again. It does not keep the original file, so have that open next to it.
- Bank layouts were built from made-up samples. If a PDF is read wrongly, open it in Import, choose "Point at the data on the page" and drag over each column. The template is remembered for later statements with the same table heading. Other files ask what each column is.
- Reminders and phone access need the Mac awake and Fourwalls running. "Start at login" in Settings keeps it running.
- Tax figures are estimates to plan with, not a return. Gains leave out charges, bonuses and splits, and a fund counts as equity unless its name says debt.
- Text in scanned statements needs macOS.
