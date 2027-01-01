"""Today's digital gold selling rate from Tickertape. This is the only place where Fourwalls reads a website, and only when the user presses the button.
The request is the same for everyone: no grams, names, cookies or sign-in."""
import json
import urllib.request
from datetime import datetime, timedelta, timezone

from .parse import to_paise

URL = "https://gold.api.tickertape.in/price?force=false&type=SELL"  # what Tickertape's own gold page asks; the page itself can be a day old


def fetch():
    try:
        with urllib.request.urlopen(urllib.request.Request(URL, headers={"User-Agent": "Mozilla/5.0"}), timeout=10) as r:
            return r.read(100_000)
    except OSError as e:
        raise ValueError("Could not get the rate from Tickertape. Check your internet connection, or type in the price yourself.") from e


def read(answer, now=None):
    """Paise for one gram. Refuses a rate that is old or makes no sense, because it would give a wrong value for the user's gold."""
    try:
        rate = json.loads(answer)["data"]
        price, until = to_paise(rate["currentPrice"])[0], datetime.fromisoformat(rate["rateValidity"])
        good = rate["type"] == "SELL" and 1_000_00 < price < 1_00_000_00 and until > (now or datetime.now(timezone.utc)) - timedelta(hours=1)
    except (TypeError, KeyError, ValueError) as e:
        raise ValueError("Tickertape has changed how it gives the rate, so it could not be read. Type in the price yourself.") from e
    if not good:
        raise ValueError("Tickertape did not show a current rate. Try again later, or type in the price yourself.")
    return price
