"""Scrape Himachal Pradesh tender-status data from the hptenders.gov.in JSON API.

The old Tender Status page (nicgep/app?page=WebTenderStatusLists) has been
retired. The new portal (https://hptenders.gov.in/#/TenderStatus) is a single
page app that reads everything from a JSON API under /nggepnic_home_service.
This script talks to that API directly instead of driving a browser:

  1. POST /rightmenu/tender-status-list  - one search per month. The first
     request carries a captcha (auto-solved via Tesseract OCR, with manual
     fallback); after that the session cookie is enough to page through results.
  2. For every tender in the list, two detail calls keyed by workItemId,
     run in parallel:
       /home/get-tender-summary-list  -> stage summary, bids list, AOC
       /home/tender-info-details      -> "View More Details" (dates, value,
                                         location, fees, EMD, covers ...)

Each tender is written to scraped_recent_tenders/<YYYY_MM>/final_<TenderID>.csv
using the same column names as the old Selenium scraper, so
concatinator_v2.py and the rest of the pipeline keep working unchanged.

Like the old scraper, the date range filters on the date the tender reached its
current stage (for AOC: the award date), not on the publish date.

Usage (from the repository root, like the old scraper):

    python Sources/TENDERS/scripts/scraper/scraper_HP_api.py 2026 11
    python Sources/TENDERS/scripts/scraper/scraper_HP_api.py 2026 11 --status AOC --status Concluded
    python Sources/TENDERS/scripts/scraper/scraper_HP_api.py 2026 11 --max-tenders 20   # quick test
"""

import argparse
import calendar
import csv
import io
import json
import re
import sys
import tempfile
import threading
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

import numpy as np
import requests
from PIL import Image
from pytesseract import image_to_string
from scipy import ndimage

BASE_URL = "https://hptenders.gov.in/nggepnic_home_service"
LIST_PATH = "/rightmenu/tender-status-list"
SUMMARY_PATH = "/home/get-tender-summary-list"
INFO_PATH = "/home/tender-info-details"
CRITERIA_PATH = "/home/tender-status-search-criteria"

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_OUT_ROOT = SCRIPT_DIR / "scraped_recent_tenders"

# Page sizes the portal's own UI offers. 70 is the largest it ever asks for.
PAGE_SIZES = (10, 20, 30, 40, 50, 60, 70)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/130.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Origin": "https://hptenders.gov.in",
    "Referer": "https://hptenders.gov.in/",
}

# Column order of the per-tender CSV. Names (including the odd ".1" suffixes and
# trailing " :") are exactly what the Selenium scraper produced, so downstream
# code that reads the raw files sees the same headers.
COLUMNS = [
    "S.No", "Bank Name", "Tender Fee in ₹", "Fee Payable To", "Fee Payable At",
    "Tender Fee Exemption Allowed", "Publish Date", "Bid Opening Date",
    "Document Download / Sale Start Date", "Document Download / Sale End Date",
    "Clarification Start Date", "Clarification End Date", "Bid Submission Start Date",
    "Bid Submission End Date", "Financial Bid Opening Date", "Name", "Address", "Title",
    "Work Description", "Pre Qualification Details", "Independent External Monitor/Remarks",
    "Tender Value in ₹", "Product Category", "Sub category", "Contract Type",
    "Bid Validity(Days)", "Period Of Work(Days)", "Location", "Pincode",
    "Pre Bid Meeting Place", "Pre Bid Meeting Address", "Pre Bid Meeting Date",
    "Bid Opening Place", "Should Allow NDA Tender", "Allow Preferential Bidder",
    "Tenderer Class", "EMD Amount in ₹", "EMD Exemption Allowed", "EMD Fee Type",
    "EMD Percentage", "EMD Payable To", "EMD Payable At", "Organisation Chain",
    "Tender Reference Number", "Tender ID", "Withdrawal Allowed", "Tender Type",
    "Form of contract", "Tender Category", "No. of Covers",
    "General Technical Evaluation Allowed", "ItemWise Technical Evaluation Allowed",
    "Payment Mode", "Is Multi Currency Allowed For BOQ", "Is Multi Currency Allowed For Fee",
    "Allow Two Stage Bidding", "Cover No", "Cover", "Document Type", "Description",
    "Tender Stage",
    # AOC
    "Contract Date :", "Total Contract Value :", "Work Completion Period in days :",
    "Updated By :", "Updated on :", "AOC document :", "AOC Description :",
    "Bid Number", "Bidder Name", "Awarded Currency", "Awarded Value",
    # Financial evaluation summary
    "Committee Chairperson/Co-ordinator Name :", "Committee Chairperson/Co-ordinator Type :",
    "Committee Members :", "Updated By :.1", "Updated on :.1", "Document :",
    # Financial bid opening summary
    "Type :", "Summary :", "Updated By :.2", "Updated On :", "Document :.1",
    "BOQ Comparative Chart :",
    # Technical evaluation summary
    "Committee Chairperson/Co-ordinator Name :.1", "Committee Chairperson/Co-ordinator Type :.1",
    "Committee Members :.1", "Updated By :.3", "Updated On :.1",
    "Financial Bid Opening Date:", "Document :.2",
    # Technical bid opening summary
    "Type :.1", "Summary :.1", "Updated By :.4", "Updated On :.2", "Document :.3",
    # Bids list
    "S.No.1", "Bid Number.1", "Bidder Name.1", "Submitted Date", "Status", "Remarks",
    "Status Updated On",
    # Not produced by the old scraper; ignored by concatinator_v2.py.
    "No. of Bids", "Tender Status", "workItemId", "Scraped On",
]


# --------------------------------------------------------------------------- #
# Captcha OCR Solver (ported from captcha.py)
# --------------------------------------------------------------------------- #
CAPTCHA_LENGTH = 6
_CAPTCHA_TESS_CONFIG = (
    "-l eng --oem 3 --psm 8 -c tessedit_char_whitelist="
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
)


def solve_captcha_bytes(image_bytes: bytes) -> str:
    """OCR a hptenders.gov.in captcha.

    The captcha is a 130x30 RGBA PNG on a transparent background: six
    characters drawn with 2 px black strokes, plus noise made of blue specks,
    thin coloured lines and solid black squares (3x3 px and larger) that often
    sit on top of the strokes.
    """
    a = np.asarray(Image.open(io.BytesIO(image_bytes)).convert("RGBA")).astype(int)
    # Text is opaque near-black. The transparent background is RGB (0,0,0) too,
    # so alpha must be checked. Blue specks and coloured lines are dropped here.
    ink = (a[..., 3] > 128) & (a[..., 0] < 100) & (a[..., 1] < 100) & (a[..., 2] < 100)

    # Strokes are 2 px wide, so anything that survives a 3x3 opening is a noise square.
    blobs = ndimage.binary_opening(ink, structure=np.ones((3, 3)))
    clean = ink & ~blobs
    # Drop stray fragments left around the squares' edges.
    labels, n = ndimage.label(clean, structure=np.ones((3, 3)))
    if n:
        sizes = ndimage.sum(clean, labels, range(1, n + 1))
        clean &= np.isin(labels, np.flatnonzero(sizes >= 6) + 1)
    # Squares sitting on a stroke cut a gap in it; regrow strokes into them.
    clean |= ndimage.binary_dilation(clean, iterations=2) & blobs

    # Tesseract wants bigger glyphs and a white margin.
    scale, pad = 4, 20
    img = Image.fromarray(np.where(clean, 0, 255).astype(np.uint8))
    img = img.resize((img.width * scale, img.height * scale), Image.NEAREST)
    canvas = Image.new("L", (img.width + 2 * pad, img.height + 2 * pad), 255)
    canvas.paste(img, (pad, pad))

    return re.sub(r"[^A-Za-z0-9]", "", image_to_string(canvas, config=_CAPTCHA_TESS_CONFIG))



class PortalError(Exception):
    """The API answered with an error we can't recover from by retrying."""


class CaptchaRequired(Exception):
    """The API wants a (new) captcha before it will answer."""


class SessionExpired(Exception):
    """The portal session timed out; a new session + captcha is needed."""


# --------------------------------------------------------------------------- #
# HTTP client
# --------------------------------------------------------------------------- #
class PortalClient:
    def __init__(self, open_captcha=True, auto_captcha=True, max_auto_attempts=5, max_auto_refetches=20,
                 timeout=60, max_retries=5):
        self.open_captcha = open_captcha
        self.auto_captcha = auto_captcha
        self.max_auto_attempts = max_auto_attempts
        self.max_auto_refetches = max_auto_refetches
        self._auto_refetches = 0      # images OCR couldn't read
        self.timeout = timeout
        self.max_retries = max_retries
        self.session = self._new_session()
        self._lock = threading.Lock()
        self._generation = 0          # bumps every time the session is re-validated
        self._probe_body = None       # search used to (re-)validate the captcha
        self._auto_failures = 0       # auto-solved captchas the server rejected

    @staticmethod
    def _new_session():
        s = requests.Session()
        s.headers.update(HEADERS)
        return s

    # -- low level ---------------------------------------------------------- #
    def _post(self, path, body):
        last_exc = None
        for attempt in range(self.max_retries):
            try:
                r = self.session.post(BASE_URL + path, json=body, timeout=self.timeout)
            except (requests.ConnectionError, requests.Timeout) as exc:
                last_exc = exc
                time.sleep(2 ** attempt)
                continue
            if r.status_code in (429, 502, 503, 504):
                last_exc = PortalError(f"HTTP {r.status_code} on {path}")
                time.sleep(2 ** attempt)
                continue
            break
        else:
            raise PortalError(f"{path} failed after {self.max_retries} attempts: {last_exc}")

        try:
            data = r.json()
        except ValueError:
            data = None

        if isinstance(data, dict) and ("error-details" in data or "status-code" in data):
            code = data.get("status-code")
            details = data.get("error-details")
            flag = data.get("flag")
            if code == 401:
                raise SessionExpired(path)
            if isinstance(details, dict) and "captcha" in details:
                # flag 6 = session gone; 1/4 = wrong captcha; 3 = "Time Exceed..."
                if flag == 6:
                    raise SessionExpired(path)
                raise CaptchaRequired(f"{details['captcha']} (flag={flag})")
            if r.status_code >= 400 or details:
                raise PortalError(f"{path} -> HTTP {r.status_code}: {details}")
        if r.status_code == 401:
            raise SessionExpired(path)
        if r.status_code >= 400:
            raise PortalError(f"{path} -> HTTP {r.status_code}: {r.text[:300]}")
        return data

    # -- captcha ------------------------------------------------------------ #
    def _ask_captcha(self):
        """Fetch a fresh captcha, solve via OCR if enabled, or fall back to user input."""
        self.session.get(BASE_URL + "/home/getToken", timeout=self.timeout)
        while True:
            img = self.session.get(
                BASE_URL + "/captcha/generate",
                params={"cd": int(time.time() * 1000)},
                timeout=self.timeout,
            )
            img.raise_for_status()

            # _auto_failures counts captchas the server rejected; _auto_refetches
            # counts images OCR couldn't read (re-fetching those costs no submission).
            auto_ok = (self.auto_captcha and self._auto_failures < self.max_auto_attempts
                       and self._auto_refetches < self.max_auto_refetches)
            if auto_ok:
                guess = solve_captcha_bytes(img.content)
                if len(guess) == CAPTCHA_LENGTH:
                    print(f"Auto-solved captcha (attempt {self._auto_failures + 1}/{self.max_auto_attempts}): '{guess}'")
                    return guess
                self._auto_refetches += 1
                time.sleep(0.5)
                continue

            if self.auto_captcha:
                print(f"\nAuto-captcha gave up ({self._auto_failures} rejected, "
                      f"{self._auto_refetches} unreadable); falling back to manual entry.")

            path = Path(tempfile.gettempdir()) / "hptenders_captcha.png"
            path.write_bytes(img.content)
            print(f"\nCaptcha image saved to: {path}")
            if self.open_captcha:
                try:
                    webbrowser.open(path.as_uri())
                except Exception:
                    pass
            text = input("Type the captcha (case-sensitive; press Enter for a new image): ").strip()
            if text:
                return text

    def start(self, search_body):
        """Run the first (count) request of a search with a captcha.

        Returns the first page of results. The search is remembered so the
        session can be re-validated later if the portal asks for a new captcha.
        """
        self._probe_body = dict(search_body)
        return self._validate(search_body)

    def _validate(self, search_body):
        self._auto_failures = 0
        self._auto_refetches = 0
        while True:
            code = self._ask_captcha()
            body = dict(search_body, isCountRequest=True, offset=0, captcha=code)
            try:
                data = self._post(LIST_PATH, body)
            except CaptchaRequired as exc:
                print(f"Captcha not accepted: {exc}. Try again.")
                if self.auto_captcha and self._auto_failures < self.max_auto_attempts:
                    self._auto_failures += 1
                continue
            except SessionExpired:
                self.session = self._new_session()
                continue
            self._auto_failures = 0
            self._generation += 1
            return data

    def _revalidate(self, seen_generation, new_session):
        with self._lock:
            if self._generation != seen_generation:
                return  # another thread already did it
            if new_session:
                print("\nPortal session expired - starting a new one.")
                self.session = self._new_session()
            else:
                print("\nThe portal is asking for a new captcha.")
            self._validate(self._probe_body)

    # -- public ------------------------------------------------------------- #
    def call(self, path, body, max_revalidations=3):
        for _ in range(max_revalidations + 1):
            gen = self._generation
            try:
                return self._post(path, body)
            except CaptchaRequired:
                self._revalidate(gen, new_session=False)
            except SessionExpired:
                self._revalidate(gen, new_session=True)
        raise PortalError(f"{path}: still asking for a captcha after {max_revalidations} tries")

    def status_names(self):
        data = self._post(CRITERIA_PATH, {})
        return [s["stringValue"] for s in data.get("tenderStatus") or []]


# --------------------------------------------------------------------------- #
# Search
# --------------------------------------------------------------------------- #
def search_body(status, from_date, to_date, page_size):
    return {
        "tenderId": None, "tenderRefNo": None, "tenderStatusValue": status,
        "keyword": None, "formOfContractValue": None, "tenderTypeValue": None,
        "tenderCategoryValue": None, "productCategoryValue": None,
        "secretariatValue": None, "organisationValue": None, "departmentValue": None,
        "divisionValue": None, "subDivisionValue": None, "branchValue": None,
        "blockValue": None, "fromDate": from_date, "toDate": to_date,
        "isCountRequest": False, "limit": str(page_size), "offset": 0,
    }


def list_tenders(client, status, from_date, to_date, page_size):
    body = search_body(status, from_date, to_date, page_size)
    first = client.start(body)
    total = first.get("tendersCount") or 0
    rows = list(first.get("tenderDetailsDto") or [])
    print(f"[{status}] {total} tenders between {from_date} and {to_date}")

    offset = len(rows)
    while offset < total:
        page = client.call(LIST_PATH, dict(body, offset=offset))
        batch = page.get("tenderDetailsDto") or []
        if not batch:
            break
        rows.extend(batch)
        offset += len(batch)
        print(f"  listed {len(rows)}/{total}", end="\r")
    print()

    unique = list({r["id"]: r for r in rows}.values())
    if len(unique) != total:
        print(f"  WARNING: portal reported {total} tenders but {len(unique)} were listed.")
    return unique, total


# --------------------------------------------------------------------------- #
# Flattening JSON -> old CSV layout
# --------------------------------------------------------------------------- #
def _v(value):
    return "" if value is None else value


def _doc(name, size):
    if not name:
        return ""
    try:
        return f"{name} ({float(size):.2f} KB)"
    except (TypeError, ValueError):
        return name


def build_rows(list_row, summary, info, scraped_on):
    """Turn the two detail responses into the old multi-row CSV layout.

    Row 0 carries every single-valued field. Tables (bank list, cover
    documents, awarded bids, bids list) run down the rows side by side, which
    is how the Selenium scraper's column-wise concat laid them out.
    """
    td = (info or {}).get("tenderDetails") or (summary or {}).get("tenderDetailListDTO") or {}
    o = (info or {}).get("tenderOtherInfo") or {}
    basic = o.get("tenderBasicDetails") or {}
    fee = o.get("tenderFeeDetails") or {}
    work = o.get("tenderWorkItemDetails") or {}
    dates = o.get("tenderCriticalDates") or {}
    emd = o.get("emdfeeDetails") or {}
    authority = o.get("tenderInvitingAuthority") or {}

    s = (summary or {}).get("tenderSummaryOtherDetails") or {}
    aoc = s.get("aocDetails") or {}
    fin_eval = s.get("financialEvalSummary") or {}
    fin_open = s.get("financialOpeningSummary") or {}
    tech_eval = s.get("technicalEvalSummary") or {}
    tech_open = s.get("technicalOpeningSummary") or {}

    row0 = {
        "Tender Fee in ₹": fee.get("tenderFee"),
        "Fee Payable To": fee.get("feePayableTo"),
        "Fee Payable At": fee.get("feePayableAt"),
        "Tender Fee Exemption Allowed": fee.get("exemptionAllowed"),
        "Publish Date": dates.get("publishDate") or basic.get("publishDate"),
        "Bid Opening Date": dates.get("bidOpeningDate"),
        "Document Download / Sale Start Date": dates.get("docSaleStartDate"),
        "Document Download / Sale End Date": dates.get("docSaleEndDate"),
        "Clarification Start Date": dates.get("clarificationStartDate"),
        "Clarification End Date": dates.get("clarificationEndDate"),
        "Bid Submission Start Date": dates.get("bidSubStartDate"),
        "Bid Submission End Date": dates.get("bidSubEndDate"),
        "Financial Bid Opening Date": dates.get("finBidOpeningDate"),
        "Name": authority.get("invitingOfficer"),
        "Address": authority.get("invitingOfficerAddress"),
        "Title": work.get("tenderTitle") or td.get("tenderTitle"),
        "Work Description": work.get("workDescription"),
        "Pre Qualification Details": work.get("preQualDetails"),
        "Independent External Monitor/Remarks": work.get("remarks"),
        "Tender Value in ₹": work.get("tenderValue"),
        "Product Category": work.get("productCategory"),
        "Sub category": work.get("productSubCategory"),
        "Contract Type": work.get("contractType"),
        "Bid Validity(Days)": work.get("bidValidity"),
        "Period Of Work(Days)": work.get("periodOfWork"),
        "Location": work.get("location"),
        "Pincode": work.get("pincode"),
        "Pre Bid Meeting Place": work.get("prebidMeetingPlace"),
        "Pre Bid Meeting Address": work.get("prebidMeetingAddress"),
        "Pre Bid Meeting Date": work.get("preBidMeetingDate"),
        "Bid Opening Place": work.get("bidOpeningPlace"),
        "Should Allow NDA Tender": work.get("allowNDATender"),
        "Allow Preferential Bidder": work.get("allowPrefBidder"),
        "Tenderer Class": work.get("tenderClass"),
        "EMD Amount in ₹": emd.get("emdAmount"),
        "EMD Exemption Allowed": emd.get("emdExemptionAllowed"),
        "EMD Fee Type": emd.get("emdFeeType"),
        "EMD Percentage": emd.get("emdPercentage"),
        "EMD Payable To": emd.get("emdPayableTo"),
        "EMD Payable At": emd.get("emdPayableAt"),
        "Organisation Chain": td.get("orgChain") or list_row.get("orgChain"),
        "Tender Reference Number": td.get("tenderRefNo") or list_row.get("tenderRefNo"),
        "Tender ID": td.get("tenderId") or list_row.get("tenderId"),
        "Withdrawal Allowed": basic.get("isAllowWithdrawl"),
        "Tender Type": basic.get("tenderType"),
        "Form of contract": basic.get("formOfContract") or td.get("formOfContract"),
        "Tender Category": basic.get("tenderCategory"),
        "No. of Covers": basic.get("noOfCovers"),
        "General Technical Evaluation Allowed": basic.get("isAllowGte"),
        "ItemWise Technical Evaluation Allowed": basic.get("isAllowItemwiseTechEval"),
        "Payment Mode": basic.get("paymentMode"),
        "Is Multi Currency Allowed For BOQ": basic.get("isAllowMultiCurrencyForBOQ"),
        "Is Multi Currency Allowed For Fee": basic.get("isAllowMultiCurrencyForFee"),
        "Allow Two Stage Bidding": basic.get("isAllowTwoStageBidding"),
        # AOC
        "Contract Date :": aoc.get("contractDate"),
        "Total Contract Value :": (
            f"{aoc.get('currencyName') or ''} {aoc.get('contractValue')}".strip()
            if aoc.get("contractValue") else None
        ),
        "Work Completion Period in days :": aoc.get("completionPeriod"),
        "Updated By :": aoc.get("signedBy") or aoc.get("tendererName"),
        "Updated on :": aoc.get("signedDate"),
        "AOC document :": _doc(aoc.get("fileName"), aoc.get("fileSize")),
        "AOC Description :": aoc.get("description"),
        # Financial evaluation
        "Committee Chairperson/Co-ordinator Name :": fin_eval.get("chairpersonName"),
        "Committee Chairperson/Co-ordinator Type :": fin_eval.get("chairpersonType"),
        "Committee Members :": fin_eval.get("financeCommitteeMember"),
        "Updated By :.1": fin_eval.get("uploadedBy"),
        "Updated on :.1": fin_eval.get("uploadedDate"),
        "Document :": _doc(fin_eval.get("fileName"), fin_eval.get("fileSize")),
        # Financial opening
        "Type :": fin_open.get("summaryType"),
        "Summary :": fin_open.get("summary"),
        "Updated By :.2": fin_open.get("opener"),
        "Updated On :": fin_open.get("updatedDate"),
        "Document :.1": fin_open.get("summaryDoc"),
        "BOQ Comparative Chart :": "BOQ Comparative Chart" if fin_open.get("boqFileName") else None,
        # Technical evaluation
        "Committee Chairperson/Co-ordinator Name :.1": tech_eval.get("chairpersonName"),
        "Committee Chairperson/Co-ordinator Type :.1": tech_eval.get("chairpersonType"),
        "Committee Members :.1": tech_eval.get("technicalCommitteeMember"),
        "Updated By :.3": tech_eval.get("uploadedBy"),
        "Updated On :.1": tech_eval.get("uploadedDate"),
        "Financial Bid Opening Date:": tech_eval.get("financialBidOpeningDate"),
        "Document :.2": _doc(tech_eval.get("fileName"), tech_eval.get("fileSize")),
        # Technical opening
        "Type :.1": tech_open.get("summaryType"),
        "Summary :.1": tech_open.get("summary"),
        "Updated By :.4": tech_open.get("opener"),
        "Updated On :.2": tech_open.get("updatedDate"),
        "Document :.3": tech_open.get("summaryDoc"),
        # Extras
        "No. of Bids": len(s.get("bidsList") or []),
        "Tender Status": td.get("tenderStatus") or list_row.get("tenderStatus"),
        "workItemId": list_row.get("id"),
        "Scraped On": scraped_on,
    }

    # ---- tables that run down the rows -------------------------------------
    banks = [
        {"S.No": i + 1, "Bank Name": b.get("paymentInstrument")}
        for i, b in enumerate(o.get("onlineBankers") or [])
    ]

    covers = []
    for cover in o.get("tenderCoverDocuments") or []:
        for j, d in enumerate(cover.get("documentDTOList") or []):
            covers.append({
                "Cover No": cover.get("sno") if j == 0 else None,
                "Cover": cover.get("coverType") if j == 0 else None,
                "Document Type": d.get("docType"),
                "Description": d.get("coverDesc"),
            })

    awarded = [
        {
            "Bid Number": a.get("bidNumber"),
            "Bidder Name": a.get("tendererName"),
            "Awarded Currency": a.get("currencyName"),
            "Awarded Value": a.get("contractValue"),
        }
        for a in s.get("aocBidsList") or []
    ]

    # The accepted bid goes first so that row 0's "Status" describes the award
    # (in the old files it was whichever bidder happened to be listed first).
    bids = sorted(
        s.get("bidsList") or [],
        key=lambda b: (not str(b.get("bidStatus") or "").startswith("Accepted"), b.get("sno") or 0),
    )
    bid_rows = [
        {
            "S.No.1": b.get("sno"),
            "Bid Number.1": b.get("bidderNumber"),
            "Bidder Name.1": b.get("bidderName"),
            "Submitted Date": b.get("bidSubmittedDate"),
            "Status": b.get("bidStatus"),
            "Remarks": b.get("bidReason"),
            "Status Updated On": b.get("bidUpdatedDate"),
        }
        for b in bids
    ]

    tables = [banks, covers, awarded, bid_rows]
    n = max([1] + [len(t) for t in tables])
    rows = [dict() for _ in range(n)]
    rows[0].update(row0)
    for table in tables:
        for i, rec in enumerate(table):
            rows[i].update(rec)
    stage = td.get("tenderStage") or list_row.get("tenderStage")
    for r in rows:
        r["Tender Stage"] = stage
    return [{c: _v(r.get(c)) for c in COLUMNS} for r in rows]


def safe_name(text, max_len=150):
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", str(text))
    return re.sub(r"\s+", " ", text).strip().rstrip(". ")[:max_len]


def write_csv(path, rows):
    tmp = path.with_suffix(".csv.part")
    with open(tmp, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        w.writerows(rows)
    tmp.replace(path)


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def parse_args(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("year", type=int)
    p.add_argument("month", type=int)
    p.add_argument("--status", action="append",
                   help='Tender status to search, by its name on the portal. Repeatable. Default: "AOC".')
    p.add_argument("--from-date", help="Override start date (YYYY-MM-DD). Default: 1st of the month.")
    p.add_argument("--to-date", help="Override end date (YYYY-MM-DD). Default: last day of the month.")
    p.add_argument("--page-size", type=int, default=70, choices=PAGE_SIZES,
                   help="Rows per list request (the portal UI offers 10-70). Default: 70.")
    p.add_argument("--workers", type=int, default=4,
                   help="Tenders fetched in parallel. Keep this modest. Default: 4.")
    p.add_argument("--max-tenders", type=int, help="Only fetch the first N tenders (for testing).")
    p.add_argument("--out-root", type=Path, default=DEFAULT_OUT_ROOT,
                   help=f"Output root. Default: {DEFAULT_OUT_ROOT}")
    p.add_argument("--overwrite", action="store_true", help="Re-fetch tenders that already have a CSV.")
    p.add_argument("--save-json", action="store_true",
                   help="Also keep the raw API responses under <out-root>/raw_json/<YYYY_MM>/.")
    p.add_argument("--no-open", action="store_true",
                   help="Don't try to open the captcha image automatically on manual fallback.")
    p.add_argument("--manual-captcha", action="store_true",
                   help="Disable automatic Tesseract OCR captcha solving and prompt immediately.")
    return p.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    if not 1 <= args.month <= 12:
        sys.exit("month must be 1-12")
    statuses = args.status or ["AOC"]
    last_day = calendar.monthrange(args.year, args.month)[1]
    from_date = args.from_date or f"{args.year}-{args.month:02d}-01"
    to_date = args.to_date or f"{args.year}-{args.month:02d}-{last_day:02d}"

    folder = f"{args.year}_{args.month:02d}"
    out_dir = args.out_root / folder
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest_dir = args.out_root / "manifests"
    manifest_dir.mkdir(parents=True, exist_ok=True)
    json_dir = args.out_root / "raw_json" / folder
    if args.save_json:
        json_dir.mkdir(parents=True, exist_ok=True)

    client = PortalClient(
        open_captcha=not args.no_open,
        auto_captcha=not args.manual_captcha,
    )
    known = client.status_names()
    for st in statuses:
        if st not in known:
            sys.exit(f'Unknown status "{st}". The portal offers: {", ".join(known)}')

    scraped_on = datetime.now().strftime("%d-%b-%Y %I:%M %p")
    t0 = time.time()

    for status in statuses:
        all_listed, total = list_tenders(client, status, from_date, to_date, args.page_size)
        listed = all_listed[: args.max_tenders] if args.max_tenders else all_listed
        if args.max_tenders:
            print(f"[{status}] --max-tenders {args.max_tenders}: processing {len(listed)} "
                  f"of {len(all_listed)} listed tenders")

        todo = []
        for row in listed:
            path = out_dir / f"final_{safe_name(row['tenderId'])}.csv"
            if path.exists() and not args.overwrite:
                continue
            todo.append((row, path))
        print(f"[{status}] {len(listed) - len(todo)} already on disk, fetching {len(todo)}")

        failures = []
        done = 0

        def fetch(row):
            wid = {"workItemId": row["id"]}
            return client.call(SUMMARY_PATH, wid), client.call(INFO_PATH, wid)

        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
            futures = {pool.submit(fetch, row): (row, path) for row, path in todo}
            for fut in as_completed(futures):
                row, path = futures[fut]
                try:
                    summary, info = fut.result()
                    write_csv(path, build_rows(row, summary, info, scraped_on))
                    if args.save_json:
                        (json_dir / f"{safe_name(row['tenderId'])}.json").write_text(
                            json.dumps({"list": row, "summary": summary, "info": info},
                                       ensure_ascii=False, indent=1),
                            encoding="utf-8",
                        )
                except Exception as exc:  # keep going; failures are listed at the end
                    failures.append({"tenderId": row.get("tenderId"), "workItemId": row.get("id"),
                                     "error": f"{type(exc).__name__}: {exc}"})
                done += 1
                if done % 25 == 0 or done == len(todo):
                    rate = done / max(time.time() - t0, 1e-6)
                    print(f"  [{status}] {done}/{len(todo)} fetched ({rate:.1f}/s), {len(failures)} failed")

        on_disk = sum(
            (out_dir / f"final_{safe_name(r['tenderId'])}.csv").exists() for r in all_listed
        )
        manifest = {
            "status": status, "from_date": from_date, "to_date": to_date,
            "portal_count": total,                 # what the portal says exists
            "listed": len(all_listed),             # what paging actually returned
            "max_tenders": args.max_tenders,       # cap for this run (null = none)
            "selected": len(listed),               # tenders this run worked on
            "already_on_disk": len(listed) - len(todo),
            "fetched_this_run": len(todo) - len(failures),
            "failed_this_run": len(failures),
            "on_disk_total": on_disk,              # listed tenders that now have a CSV
            "complete": on_disk == total and len(all_listed) == total,
            "failures": failures, "scraped_on": scraped_on,
            "tenders": [{"tenderId": r["tenderId"], "workItemId": r["id"],
                         "tenderStage": r.get("tenderStage"),
                         "on_disk": (out_dir / f"final_{safe_name(r['tenderId'])}.csv").exists()}
                        for r in all_listed],
        }
        mpath = manifest_dir / f"{folder}_{safe_name(status)}.json"
        mpath.write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")

        if failures:
            print(f"[{status}] {len(failures)} tenders failed - rerun the same command to retry them "
                  f"(see {mpath}).")
        print(f"[{status}] done -> {out_dir}  ({on_disk}/{total} of the portal's tenders on disk"
              f"{'' if manifest['complete'] else ', INCOMPLETE'})")

    print(f"Finished in {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()