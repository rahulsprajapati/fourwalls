"""Reminders on this Mac and, if turned on, by the user's own email account."""
import smtplib
import ssl
import subprocess
from datetime import date, timedelta
from email.message import EmailMessage

from . import tax as taxes
from .parse import rupees
from .reports import dues

CARD_DAYS, TAX_DAYS = (1, 3, 7), (1, 7, 15)


def _step(days, steps):
    """The reminder that applies now. A Mac asleep on the 3-day mark still gets it on day 2."""
    return next((s for s in steps if 0 <= days <= s), None)


def _when(d, days):
    return f"{d:%d %b %Y}".lstrip("0") + (", today" if days == 0 else ", tomorrow" if days == 1 else f", in {days} days")


def messages(c, today, tax=True):
    """[(key, text, amount in paise or None)] that should have been sent by today."""
    out = []
    for s in dues(c, today):
        if not s["paid"] and (step := _step(s["days"], CARD_DAYS)) is not None:
            out.append((f"card-{s['id']}-{step}", f"{s['bank']} card {s['last4']}: bill due on {_when(date.fromisoformat(s['due_date']), s['days'])}.", s["total_due"]))
    if tax:
        for d in (date(y, m, 15) for y in (today.year, today.year + 1) for m in (3, 6, 9, 12)):
            if (step := _step((d - today).days, TAX_DAYS)) is not None:
                who = taxes.due_on(c, d, today)
                out.append((f"tax-{d}-{step}", f"Advance tax is due on {_when(d, (d - today).days)}." + (f" Fourwalls estimates tax for {', '.join(n for n, _ in who)}." if who else ""), sum(a for _, a in who) or None))
        # TDS taken from salaries or fees goes to the government by the 7th of the next month, and by 30 April for March
        for m in (today.replace(day=1), (today.replace(day=1) + timedelta(days=32)).replace(day=1)):
            d, before = m.replace(day=30 if m.month == 4 else 7), m - timedelta(days=62)
            if (step := _step((d - today).days, (1, 3))) is not None and c.execute("SELECT 1 FROM v WHERE category='TDS' AND kind='tax' AND amount<0 AND date>=?", (before.isoformat(),)).fetchone():
                out.append((f"tds-{d}-{step}", f"If you deducted TDS last month, it is due on {_when(d, (d - today).days)}.", None))
    return out


def notify(text):
    """Text is passed as an argument, never as part of the script."""
    try:
        return subprocess.run(["osascript", "-e", "on run argv", "-e", 'display notification (item 1 of argv) with title "Fourwalls"', "-e", "end run", text],
                              capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def email(cfg, password, lines):
    """cfg: host, port, user, to. Always encrypted. Raises ValueError with a reason the user can act on."""
    m = EmailMessage()
    m["Subject"], m["From"], m["To"] = "Fourwalls reminder", cfg["user"], cfg["to"]
    m.set_content("\n".join(lines) + "\n")
    port, tls = int(cfg["port"]), ssl.create_default_context()
    try:
        with (smtplib.SMTP_SSL(cfg["host"], port, timeout=20, context=tls) if port == 465 else smtplib.SMTP(cfg["host"], port, timeout=20)) as s:
            if port != 465:
                s.starttls(context=tls)
            s.login(cfg["user"], password)
            s.send_message(m)
    except smtplib.SMTPAuthenticationError as e:
        raise ValueError("The mail server refused the user name or password. Gmail and some others need an app password.") from e
    except smtplib.SMTPNotSupportedError as e:
        raise ValueError("The mail server does not offer an encrypted connection, so nothing was sent.") from e
    except (OSError, smtplib.SMTPException) as e:
        raise ValueError(f"The email could not be sent ({type(e).__name__}). Check the server name and port.") from e


def lines(found, amounts):
    return [text + (f" Total due: ₹{rupees(p)}." if amounts and p else "") for _, text, p in found]
