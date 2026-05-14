"""
FNSW Girls' Youth League One - U16 Results Scraper
Parses match results from Football NSW competitions website.

Requirements:
    pip install selenium webdriver-manager

Usage:
    python fnsw_u16_results.py
"""

from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import TimeoutException
from webdriver_manager.chrome import ChromeDriverManager
from datetime import datetime, date
import csv
import os
import time
import re
from twilio.rest import Client

# ── Configuration ─────────────────────────────────────────────────────────────

URL = (
    "https://competitions.footballnsw.com.au/results"
    "?season=wOmelzGd02"
    "&date_range=default"
    "&competition=Bjma00jVdR"
    "&league=BjmaxgxqdR"
    "&timezone=Australia%2FSydney"
)

# Only include results on or after this date (YYYY, MM, DD)
FILTER_FROM_DATE = date(2025, 4, 1)

# Set True to save numbered page text to debug_structure.txt
DEBUG = False

# CSV file that persists results between runs (saved alongside this script)
CSV_PATH = "fnsw_u16_results.csv"
CSV_FIELDS = ["date", "home_team", "home_score", "away_score", "away_team"]

# ── Date parsing ──────────────────────────────────────────────────────────────

# Matches "Sun 10 May 2026", "Sat 09 May 2026", etc.
DATE_RE = re.compile(
    r"^(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\s+(\d{1,2})\s+"
    r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+(\d{4})$",
    re.I,
)

# Matches "2 - 1", "10 - 0", etc. — capped at 30 to avoid false positives
SCORE_RE = re.compile(r"^(\d{1,2})\s*-\s*(\d{1,2})$")


def parse_date_line(line: str):
    """Return a date object if line is a match date, else None."""
    m = DATE_RE.match(line.strip())
    if not m:
        return None
    try:
        return datetime.strptime(f"{m.group(1)} {m.group(2)} {m.group(3)}", "%d %b %Y").date()
    except ValueError:
        return None


def fmt_date(d) -> str:
    return d.strftime("%d %b %Y") if d else "Unknown"


# ── Driver ────────────────────────────────────────────────────────────────────

def create_driver() -> webdriver.Chrome:
    options = Options()
    options.add_argument("--headless=new")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--disable-gpu")
    options.add_argument("--window-size=1920,1080")
    options.add_argument(
        "user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    )
    service = Service(ChromeDriverManager().install())
    return webdriver.Chrome(service=service, options=options)


def wait_for_page(driver: webdriver.Chrome, timeout: int = 25) -> None:
    try:
        WebDriverWait(driver, timeout).until(
            EC.presence_of_element_located(
                (By.XPATH, "//*[contains(text(),'Full Time')]")
            )
        )
    except TimeoutException:
        print("[Warning] Timed out waiting for 'Full Time' — continuing anyway.")


# ── Extraction ────────────────────────────────────────────────────────────────

def extract_results(driver: webdriver.Chrome) -> list:
    """
    Parse the visible page text using the known block structure:

        <date line>          e.g. "Sun 10 May 2026"  (repeated per match on same day)
        <time>               e.g. "14:15"
        Full Time
        <home team>          e.g. "Northern Tigers FC U16 Female"
        <score>              e.g. "1 - 1"
        <away team>          e.g. "Sydney Olympic FC U16 Female"
        <competition | age>  e.g. "FNSW Girls' Youth League One | U16"
        <ground>
        <round>              e.g. "Round 10"
        Match Centre
    """
    body = driver.find_element(By.TAG_NAME, "body").text
    lines = [ln.strip() for ln in body.splitlines() if ln.strip()]

    if DEBUG:
        with open("debug_structure.txt", "w", encoding="utf-8") as f:
            for i, ln in enumerate(lines):
                f.write(f"{i:4d}  {ln}\n")
        print("[Debug] Saved debug_structure.txt")

    results = []
    i = 0

    while i < len(lines):
        # Look for "Full Time" as the anchor for each match block
        if lines[i] != "Full Time":
            i += 1
            continue

        # "Full Time" found — now pick up context around it
        # Line before "Full Time" is the kick-off time (e.g. "14:15")
        # Line before that is the date (e.g. "Sun 10 May 2026") — but dates
        # repeat only at the start of a day group, so we scan back for the
        # most recent date line we've seen.
        #
        # Safer: scan backwards from current position for the nearest date line.
        match_date = None
        for back in range(i - 1, max(i - 5, -1), -1):
            d = parse_date_line(lines[back])
            if d:
                match_date = d
                break

        # Lines after "Full Time":
        #   i+1 = home team
        #   i+2 = score
        #   i+3 = away team
        #   i+4 = "FNSW Girls' Youth League One | U16" (or similar)
        if i + 4 >= len(lines):
            i += 1
            continue

        home_team  = lines[i + 1]
        score_line = lines[i + 2]
        away_team  = lines[i + 3]
        comp_line  = lines[i + 4]

        # Validate score
        score_m = SCORE_RE.match(score_line)
        if not score_m:
            i += 1
            continue

        home_score = score_m.group(1)
        away_score = score_m.group(2)

        # Only keep U16 matches (the competition line contains "| U16")
        if "u16" not in comp_line.lower():
            i += 5
            continue

        results.append({
            "date_obj":   match_date,
            "date":       fmt_date(match_date),
            "home_team":  home_team,
            "away_team":  away_team,
            "home_score": home_score,
            "away_score": away_score,
        })

        i += 5  # jump past this block

    return results


# ── Filtering ─────────────────────────────────────────────────────────────────

def filter_by_date(results: list) -> list:
    kept    = [r for r in results if r["date_obj"] is None or r["date_obj"] >= FILTER_FROM_DATE]
    dropped = len(results) - len(kept)
    if dropped:
        print(f"[Info] Excluded {dropped} result(s) before {FILTER_FROM_DATE.strftime('%d %b %Y')}.")
    return kept


# ── CSV helpers ───────────────────────────────────────────────────────────────

def match_key(r: dict) -> tuple:
    """Unique identity for a match: date + both teams. Scores can be corrected."""
    return (r["date"], r["home_team"].lower(), r["away_team"].lower())


def load_csv() -> tuple:
    """
    Load existing results from CSV.
    Returns (list of row dicts, set of match keys already stored).
    """
    if not os.path.exists(CSV_PATH):
        return [], set()

    rows, keys = [], set()
    with open(CSV_PATH, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            rows.append(row)
            keys.add(match_key(row))
    return rows, keys


def append_to_csv(new_results: list) -> None:
    """Append new result rows to the CSV, creating it with a header if needed."""
    write_header = not os.path.exists(CSV_PATH)
    with open(CSV_PATH, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS, extrasaction="ignore")
        if write_header:
            writer.writeheader()
        for r in new_results:
            writer.writerow(r)
    print(f"[Info] Saved {len(new_results)} new result(s) to {CSV_PATH}")


# ── Output ────────────────────────────────────────────────────────────────────

def print_results(results: list, heading: str) -> None:
    if not results:
        return

    results.sort(key=lambda r: r.get("date_obj") or date.max)

    print(f"\n{'=' * 78}")
    print(f"  {heading}  ({len(results)} match(es))")
    print(f"{'=' * 78}")
    print(f"{'Date':<14}  {'Home Team':<30}  {'Score':^7}  {'Away Team'}")
    print(f"{'-' * 78}")
    for r in results:
        score = f"{r['home_score']} \u2013 {r['away_score']}"
        print(f"{r['date']:<14}  {r['home_team']:<30}  {score:^7}  {r['away_team']}")
    print(f"{'=' * 78}\n")


# ── Main ──────────────────────────────────────────────────────────────────────

def main() -> None:
    sent = 0
    while sent < 10:
        print("[Info] Launching browser...")
        driver = create_driver()

        try:
            driver.get(URL)
            print(f"[Info] Page title: {driver.title}")
            wait_for_page(driver)
            time.sleep(3)

            scraped = extract_results(driver)
            print(f"[Info] Scraped {len(scraped)} U16 result(s) from page.")

            if not scraped:
                print("[Info] No results found. Re-run with DEBUG = True to inspect page structure.")
                return

            scraped = filter_by_date(scraped)

            # Load what we already have
            _existing_rows, existing_keys = load_csv()

            # Split into new vs already-known
            new_results  = [r for r in scraped if match_key(r) not in existing_keys]
            seen_results = [r for r in scraped if match_key(r) in existing_keys]

            if new_results:
                append_to_csv(new_results)
                print_results(
                    new_results,
                    f"FNSW Girls\u2019 Youth League One \u2013 U16  NEW results"
                )

                for r in new_results:
                    score = f"{r['home_score']} \u2013 {r['away_score']}"
                    msg = "\n" + f"{r['date']:<14}  {r['home_team']:<30}  {score:^7}  {r['away_team']}"
                    send_sms("+61415390174", msg)
                    send_sms("+61492915525", msg)
                    sent = sent + 1
            else:
                print("\n[Info] No new results since last run.\n")

            if seen_results:
                print(f"[Info] {len(seen_results)} result(s) already in {CSV_PATH} — not shown.")

        finally:
            driver.quit()
            print("[Info] Browser closed.")
        time.sleep(300)

def send_sms(to: str, body: str) -> None:
    ACCOUNT_SID = "ACd4ccf248b6313415f27577feeaa6b0f2"
    # AUTH_TOKEN = "b2cbc184f2081d224e5a8b155c852e6d"
    AUTH_TOKEN = "397d1d406364cbea7056ceba33a1bca6"

    # Your Twilio phone number (from Console > Phone Numbers)
    FROM_NUMBER = "+12298007523"

    client = Client(ACCOUNT_SID, AUTH_TOKEN)
    message = client.messages.create(
        to=to,
        from_=FROM_NUMBER,
        body=body,
    )
    print(f"Message sent! SID: {message.sid}")

if __name__ == "__main__":
    main()
