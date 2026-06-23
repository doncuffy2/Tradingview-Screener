import os
import json
import time
from datetime import datetime, timedelta

from playwright.sync_api import sync_playwright
import gspread
from google.oauth2.service_account import Credentials

SHEET_ID = "1O1QeF3y3z9M_6Obi0ZlWIP46pSU8-rWjo1ikXBQNyhk"
TAB_NAME = "Inside Biz Preforeclosures"
PREFORECLOSURE_URL = "https://www.insidebiz.com/local/preforeclosures"
DAYS_OUT = 30

HEADERS = ["Address", "Owner Name", "Auction Date", "Loan/Debt Amount", "Date Added"]


def get_sheet():
    creds_json = os.environ.get("GOOGLE_CREDENTIALS_JSON")
    if not creds_json:
        raise ValueError("GOOGLE_CREDENTIALS_JSON environment variable not set")

    creds_dict = json.loads(creds_json)
    scopes = ["https://www.googleapis.com/auth/spreadsheets"]
    creds = Credentials.from_service_account_info(creds_dict, scopes=scopes)
    client = gspread.authorize(creds)
    sheet = client.open_by_key(SHEET_ID).worksheet(TAB_NAME)
    return sheet


def get_existing_entries(sheet):
    rows = sheet.get_all_values()
    if len(rows) <= 1:
        return set()
    # Use address + auction date as unique key
    return {(row[0].strip(), row[2].strip()) for row in rows[1:] if len(row) >= 3}


def ensure_headers(sheet):
    first_row = sheet.row_values(1)
    if first_row != HEADERS:
        sheet.insert_row(HEADERS, 1)


def scrape_preforeclosures():
    results = []
    cutoff_date = datetime.today() + timedelta(days=DAYS_OUT)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36"
        )
        page = context.new_page()

        print(f"Loading {PREFORECLOSURE_URL} ...")
        page.goto(PREFORECLOSURE_URL, wait_until="networkidle", timeout=60000)
        time.sleep(3)

        # Paginate through all results
        while True:
            page.wait_for_selector("body", timeout=10000)
            listings = page.query_selector_all(".preforeclosure-listing, .listing-item, article, .property-row")

            if not listings:
                # Fallback: dump page text for debugging
                print("WARNING: No listings found with default selectors. Page title:", page.title())
                print("Page URL:", page.url)
                # Try to find any table rows
                listings = page.query_selector_all("tr")

            print(f"Found {len(listings)} listing elements on this page")

            for listing in listings:
                try:
                    text = listing.inner_text()
                    lines = [l.strip() for l in text.split("\n") if l.strip()]

                    address = extract_field(listing, [
                        ".address", ".property-address", "[class*='address']", "td:nth-child(1)"
                    ]) or (lines[0] if lines else "")

                    owner = extract_field(listing, [
                        ".owner", ".owner-name", "[class*='owner']", "td:nth-child(2)"
                    ]) or ""

                    auction_date_str = extract_field(listing, [
                        ".auction-date", ".sale-date", "[class*='auction']", "[class*='date']", "td:nth-child(3)"
                    ]) or ""

                    loan_amount = extract_field(listing, [
                        ".amount", ".loan-amount", ".debt", "[class*='amount']", "[class*='loan']", "td:nth-child(4)"
                    ]) or ""

                    if not address or not auction_date_str:
                        continue

                    auction_date = parse_date(auction_date_str)
                    if auction_date is None:
                        continue

                    if auction_date >= cutoff_date:
                        results.append({
                            "address": address,
                            "owner": owner,
                            "auction_date": auction_date.strftime("%m/%d/%Y"),
                            "loan_amount": loan_amount,
                        })

                except Exception as e:
                    print(f"Error parsing listing: {e}")
                    continue

            # Check for next page
            next_btn = page.query_selector("a.next, a[rel='next'], .pagination .next, button.next-page")
            if next_btn:
                next_btn.click()
                page.wait_for_load_state("networkidle", timeout=30000)
                time.sleep(2)
            else:
                break

        browser.close()

    return results


def extract_field(element, selectors):
    for sel in selectors:
        try:
            el = element.query_selector(sel)
            if el:
                text = el.inner_text().strip()
                if text:
                    return text
        except Exception:
            continue
    return None


def parse_date(date_str):
    formats = ["%m/%d/%Y", "%m-%d-%Y", "%B %d, %Y", "%b %d, %Y", "%Y-%m-%d"]
    for fmt in formats:
        try:
            return datetime.strptime(date_str.strip(), fmt)
        except ValueError:
            continue
    return None


def main():
    print(f"Starting insidebiz.com preforeclosure scrape — {datetime.today().strftime('%Y-%m-%d')}")
    print(f"Looking for auction dates 30+ days out (after {(datetime.today() + timedelta(days=DAYS_OUT)).strftime('%m/%d/%Y')})")

    sheet = get_sheet()
    ensure_headers(sheet)
    existing = get_existing_entries(sheet)
    print(f"{len(existing)} existing entries in sheet")

    listings = scrape_preforeclosures()
    print(f"{len(listings)} qualifying listings found")

    today_str = datetime.today().strftime("%m/%d/%Y")
    new_rows = []
    for item in listings:
        key = (item["address"], item["auction_date"])
        if key not in existing:
            new_rows.append([
                item["address"],
                item["owner"],
                item["auction_date"],
                item["loan_amount"],
                today_str,
            ])

    if new_rows:
        sheet.append_rows(new_rows, value_input_option="USER_ENTERED")
        print(f"Added {len(new_rows)} new rows to sheet")
    else:
        print("No new listings to add")


if __name__ == "__main__":
    main()
