"""
Zimbabwe Fuel Pulse scraper.

Reads the current fuel, LPG and electricity prices from the ZERA homepage and writes:
  - data.json     (latest prices, shown on the dashboard)
  - history.json  (one entry per petrol/diesel price change, used for the chart)

Design rules:
  1. No hardcoded fallback prices. If anything cannot be read, the script
     prints an error, exits with code 1, and leaves existing files untouched.
     (This lets a scheduled GitHub Action show a red run instead of silently
     publishing stale numbers with a fresh date.)
  2. The petrol blend name (E5, E20, ...) is read from the page, not assumed.
  3. Prices are sanity-checked before anything is saved.
  4. Every successful run stamps data.json with "checked_at" (UTC), so the site
     can warn visitors if the scraper has stopped running.
  5. Matching ignores upper/lower case. ZERA changed "As Of:" to "As of:" on
     11 Dec 2026, which broke a case-sensitive pattern and stopped the updates.
  6. History only gets a new entry when the petrol or diesel price actually
     changed. ZERA's "As of" date also moves when only LPG or electricity
     changes, and a repeated petrol/diesel pair would hide the real
     "up/down since" comparison on the site.
"""

import json
import re
import sys
from datetime import datetime, timezone
from html import unescape

import requests

URL = "https://www.zera.co.zw/"
DATA_FILE = "data.json"
HISTORY_FILE = "history.json"
HISTORY_LIMIT = 30  # keep the last 30 price changes for the chart

# Sanity limits, to catch a scrape that grabbed the wrong number.
USD_MIN, USD_MAX = 0.5, 10.0
ZIG_MIN, ZIG_MAX = 5.0, 500.0


def fetch_text():
    """Download the ZERA homepage and return it as one line of plain text."""
    response = requests.get(
        URL,
        timeout=20,
        headers={"User-Agent": "Mozilla/5.0 (zim-fuel-web price tracker)"},
    )
    response.raise_for_status()

    html = response.text
    # Remove scripts and styles, then strip every remaining tag.
    html = re.sub(r"(?is)<(script|style).*?</\1>", " ", html)
    text = re.sub(r"(?s)<[^>]+>", " ", html)
    text = unescape(text)
    # Collapse all whitespace (including line breaks) into single spaces.
    return re.sub(r"\s+", " ", text)


def context_snippet(text):
    """A short piece of the page around the price block, to help debug a failure."""
    i = text.lower().find("fuel prices")
    if i == -1:
        return text[:300]
    return text[max(0, i - 80): i + 400]


def parse(text):
    """Pull the date and the petrol and diesel prices out of the page text."""
    # Examples: "As Of: 07-12-2026" and "As of: 11-12-2026"
    date_match = re.search(r"As\s+of:?\s*(\d{2}-\d{2}-\d{4})", text, re.I)

    # Example after tag stripping:
    # Petrol Blend (E20) $ 1.98 USD Per Litre - per zwg $ 52.63 ZWG Per Litre
    petrol_match = re.search(
        r"Petrol Blend \((E\d+)\)\s*\$\s*(\d+\.\d+)\s*USD Per Litre"
        r".{0,60}?\$\s*(\d+\.\d+)\s*ZWG Per Litre",
        text,
        re.I,
    )

    # Example: Diesel (D50) $ 2.01 USD Per Litre $ 53.31 ZWG Per Litre
    diesel_match = re.search(
        r"Diesel \(D50\)\s*\$\s*(\d+\.\d+)\s*USD Per Litre"
        r".{0,60}?\$\s*(\d+\.\d+)\s*ZWG Per Litre",
        text,
        re.I,
    )

    missing = [
        name
        for name, match in (
            ("date", date_match),
            ("petrol", petrol_match),
            ("diesel", diesel_match),
        )
        if match is None
    ]
    if missing:
        raise ValueError(
            "Could not find these on the ZERA page: " + ", ".join(missing)
            + ". The page layout or wording may have changed.\n"
            + "Page text near the price block:\n  " + context_snippet(text)
        )

    data = {
        "last_updated": date_match.group(1),
        "petrol": {
            "blend": petrol_match.group(1).upper(),
            "usd": petrol_match.group(2),
            "zig": petrol_match.group(3),
        },
        "diesel": {
            "usd": diesel_match.group(1),
            "zig": diesel_match.group(2),
        },
    }

    # Optional extras (LPG, electricity). If one cannot be read, it is left out
    # with a warning, so a layout change never blocks the fuel prices.
    lpg_match = re.search(
        r"LPG\s*\$\s*(\d+\.\d+)\s*USD Per Kg.{0,60}?\$\s*(\d+\.\d+)\s*ZWG Per Kg",
        text,
        re.I,
    )
    elec_match = re.search(
        r"Electricity\s*\$\s*(\d+\.\d+)\s*USD Per\s+(?:first\s+)?(\d+)\s+Units?"
        r".{0,60}?\$\s*(\d+\.\d+)\s*ZWG",
        text,
        re.I,
    )
    if lpg_match:
        data["lpg"] = {"usd": lpg_match.group(1), "zig": lpg_match.group(2)}
    else:
        print("WARNING: LPG price not found on the page, skipping it.", file=sys.stderr)
    if elec_match:
        data["electricity"] = {
            "usd": elec_match.group(1),
            "units": elec_match.group(2),
            "zig": elec_match.group(3),
        }
    else:
        print("WARNING: electricity price not found on the page, skipping it.", file=sys.stderr)
    for extra in ("lpg", "electricity"):
        if extra in data and not (
            0.1 <= float(data[extra]["usd"]) <= 100 and 1 <= float(data[extra]["zig"]) <= 5000
        ):
            print(f"WARNING: {extra} price looks wrong, skipping it.", file=sys.stderr)
            del data[extra]

    # Make sure the date is a real date.
    datetime.strptime(data["last_updated"], "%d-%m-%Y")

    # Make sure the numbers are believable.
    for fuel in ("petrol", "diesel"):
        usd = float(data[fuel]["usd"])
        zig = float(data[fuel]["zig"])
        if not (USD_MIN <= usd <= USD_MAX):
            raise ValueError(f"{fuel} USD price looks wrong: {usd}")
        if not (ZIG_MIN <= zig <= ZIG_MAX):
            raise ValueError(f"{fuel} ZiG price looks wrong: {zig}")

    return data


def load_history():
    try:
        with open(HISTORY_FILE, "r") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def update_history(data):
    """Record a new history entry only when the petrol or diesel price changed."""
    history = load_history()

    # Store dates as YYYY-MM-DD so they match the existing history entries.
    iso_date = datetime.strptime(data["last_updated"], "%d-%m-%Y").strftime("%Y-%m-%d")
    petrol = float(data["petrol"]["usd"])
    diesel = float(data["diesel"]["usd"])

    if any(entry.get("date") == iso_date for entry in history):
        return False

    if history:
        latest = max(history, key=lambda entry: entry["date"])
        if float(latest["petrol"]) == petrol and float(latest["diesel"]) == diesel:
            return False

    history.append({"date": iso_date, "petrol": petrol, "diesel": diesel})
    history.sort(key=lambda entry: entry["date"])
    history = history[-HISTORY_LIMIT:]

    with open(HISTORY_FILE, "w") as f:
        json.dump(history, f, indent=4)
    return True


def main():
    try:
        data = parse(fetch_text())
    except Exception as error:
        print(
            f"SCRAPE FAILED. Existing files were left untouched.\nReason: {error}",
            file=sys.stderr,
        )
        sys.exit(1)

    # Proof that the scraper ran and read the page successfully just now.
    data["checked_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    with open(DATA_FILE, "w") as f:
        json.dump(data, f, indent=4)

    added = update_history(data)

    print("Scrape successful.")
    print(f"  Date:   {data['last_updated']}")
    print(
        f"  Petrol ({data['petrol']['blend']}): "
        f"${data['petrol']['usd']} / ZiG {data['petrol']['zig']}"
    )
    print(f"  Diesel (D50): ${data['diesel']['usd']} / ZiG {data['diesel']['zig']}")
    if "lpg" in data:
        print(f"  LPG: ${data['lpg']['usd']} per kg / ZiG {data['lpg']['zig']}")
    if "electricity" in data:
        e = data["electricity"]
        print(f"  Electricity (first {e['units']} units): ${e['usd']} / ZiG {e['zig']}")
    print(
        "  History: "
        + ("new entry added" if added else "no new petrol or diesel change to record")
    )


if __name__ == "__main__":
    main()
