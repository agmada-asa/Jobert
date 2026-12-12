"""
Direct sources for Jobert: employer job boards and an open internship list.

Trackr lists roles late and misses some. This module goes to the source:

  * Employer applicant-tracking systems (ATS). Greenhouse, Lever, Ashby,
    SmartRecruiters, Workable and Oracle Recruiting all publish the same
    postings an employer's careers page shows through public JSON endpoints.
    Workday does too, but rate-limits hard, so it is polled best-effort.
  * SimplifyJobs' open internship list (its machine-readable listings.json),
    filtered to UK locations.

Boards are discovered automatically from the apply links Trackr gives (every
employer Trackr has ever linked to on one of these systems becomes a board we
poll directly) and can be added by hand in sources_state.json ("boards") or
with `python sources.py probe <company-slug> ...`.

The first time a board is polled, its current roles are a backlog rather than
news. They are marked as seen and only the recent ones are collected into a
single catch-up digest, so adding a board never floods the chat.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Iterable
from urllib.parse import parse_qs, urlparse, urlunparse

import requests

SOURCES_STATE_FILE = "sources_state.json"

HEADERS: dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/123.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
}
TIMEOUT = (5, 20)

# A new board's roles posted within this many days go in the catch-up digest;
# older ones are marked as seen silently.
BASELINE_DIGEST_DAYS = 30
# After a board's first poll, a "new" role posted longer ago than this is a
# re-listing or a reshuffle, not news. It is marked as seen silently.
STALE_DAYS = 45
# How long a sent role's link and title keys block repeats.
SENT_KEY_DAYS = 200
# Boards that return 404 this many runs in a row are switched off.
MAX_NOT_FOUND_RUNS = 6
# Workday sorts newest first; read this many pages of 20 per board.
WORKDAY_PAGES = 3
SIMPLIFY_LISTINGS_URL = (
    "https://raw.githubusercontent.com/SimplifyJobs/Summer2027-Internships/"
    "dev/.github/scripts/listings.json"
)

# ---------------------------------------------------------------------------
# Filters
# ---------------------------------------------------------------------------

_STUDENT_ROLE = re.compile(
    r"\bintern(?:ship)?s?\b|\bplacements?\b|industrial\s+(?:trainee|year)|"
    r"year\s+in\s+industry|sandwich\s+year|\bspring\s+(?:week|insight|intern|programme|program)|"
    r"\binsight\s+(?:week|programme|program|day|event)|work\s+experience|"
    r"summer\s+(?:analyst|associate|programme|program|student)|\bco-?op\b|"
    r"\bundergraduate\b|\bstudent\b|discovery\s+(?:week|programme|program|day)",
    re.IGNORECASE,
)
_NEVER_STUDENT_ROLE = re.compile(
    r"\b(?:phd|postdoc|doctoral|recruiter|recruitment|talent\s+acquisition)\b|"
    r"apprentice",
    re.IGNORECASE,
)
# Senior-sounding words rule a role out unless a student word comes after
# them: "Product Manager Intern" stays, "Internship Programme Manager" goes.
_SENIOR_WORD = re.compile(
    r"\b(?:manager|director|head\s+of|lead|principal|senior|staff|"
    r"coordinator|partner|ambassador|mentor|supervisor|graduate\s+scheme)\b",
    re.IGNORECASE,
)
_STUDENT_WORD_AFTER = re.compile(
    r"\b(?:intern(?:ship)?s?|placement|student|undergraduate)\b", re.IGNORECASE
)


def _not_student_role(title: str) -> bool:
    if _NEVER_STUDENT_ROLE.search(title):
        return True
    last_senior = None
    for last_senior in _SENIOR_WORD.finditer(title):
        pass
    if last_senior is None:
        return False
    return not _STUDENT_WORD_AFTER.search(title, last_senior.end())
_TECH_ROLE = re.compile(
    r"software|develop(?:er|ment)|\bdata\b|machine\s+learning|\bml\b|\bai\b|"
    r"artificial\s+intelligence|\bquant|technolog|\btech\b|computer|computing|"
    r"cyber|security|cloud|infrastructure|platform|devops|\bsre\b|reliability|"
    r"digital|algorithm|analytics|robotic|firmware|embedded|hardware|silicon|"
    r"\bfpga\b|\bchip|electronic|research|trading|systems|programm|"
    r"full[\s-]?stack|front[\s-]?end|back[\s-]?end|\bweb\b|mobile|\bios\b|"
    r"android|game|graphics|network|automation|product|engineer",
    re.IGNORECASE,
)
_IT_ROLE = re.compile(r"\bIT\b")
_NON_TECH_DISCIPLINE = re.compile(
    r"mechanical|civil\b|chemical|structural|manufactur|aerodynamic|materials|"
    r"process\s+engineer|quality\s+engineer|procurement|marketing|\bsales\b|"
    r"\bhr\b|human\s+resources|people\s+team|legal|audit|\btax\b|accounting|"
    r"supply\s+chain|communications|facilities|customer\s+service|finance\s+(?:intern|placement)|"
    r"commercial|logistics|operations\s+(?:intern|placement)|actuar|"
    r"key\s+account|employee\s+experience|consulting\s+intern|\bpayments\s+intern|"
    r"business\s+development|geoscience|real\s+estate|\bgis\b",
    re.IGNORECASE,
)
_STRONG_TECH = re.compile(
    r"software|develop(?:er|ment)|\bdata\b|machine\s+learning|\bml\b|\bai\b|"
    r"\bquant|cyber|computer|computing|cloud|devops|algorithm|technology",
    re.IGNORECASE,
)

_UK_COUNTRY_CODES = {"gb", "uk", "gbr"}
_UK_NAMED = re.compile(
    r"united\s+kingdom|\buk\b|\bu\.k\.|great\s+britain|\bgbr?\b|\bengland\b|"
    r"\bscotland\b|\bwales\b|northern\s+ireland",
    re.IGNORECASE,
)
_UK_PLACES = re.compile(
    r"\b(?:london|manchester|edinburgh|glasgow|cambridge|oxford|bristol|"
    r"birmingham|leeds|belfast|cardiff|newcastle|sheffield|nottingham|"
    r"liverpool|southampton|brighton|guildford|milton\s+keynes|swindon|"
    r"warrington|coventry|derby|harwell|stevenage|farnborough|filton|"
    r"bracknell|basingstoke|cheltenham|chester|exeter|leicester|aberdeen|"
    r"dundee|swansea|canary\s+wharf)\b",
    re.IGNORECASE,
)
# "London, ON", "Cambridge, MA", "Exeter, NH": a place name followed by a US
# state or Canadian province code, or a non-UK country, is not in the UK.
_NOT_UK = re.compile(
    r",\s*(?:[A-Z]{2})\b(?<!UK)(?<!GB)|"
    r"(?i:united\s+states|\busa\b|canada|australia|\bindia\b|"
    r"ireland(?<!northern\sireland))",
)


def is_student_role(title: str) -> bool:
    return bool(_STUDENT_ROLE.search(title)) and not _not_student_role(title)


def is_tech_role(title: str) -> bool:
    """A CS student would want it: a tech role, not another engineering discipline."""
    if _NON_TECH_DISCIPLINE.search(title) and not _STRONG_TECH.search(title):
        return False
    return bool(_TECH_ROLE.search(title) or _IT_ROLE.search(title))


def is_uk(location: str, country: str = "") -> bool:
    """True if the country code is the UK or any listed location is in the UK."""
    country = (country or "").strip().lower()
    if country in _UK_COUNTRY_CODES or "united kingdom" in country:
        return True
    for part in re.split(r"[;|/]|\s+or\s+", location or ""):
        if _UK_NAMED.search(part):
            return True
        if _UK_PLACES.search(part) and not _NOT_UK.search(part):
            return True
    return False


def role_kind(title: str) -> tuple[str, str]:
    """Telegram label and emoji, matching Trackr's categories."""
    lowered = title.lower()
    if re.search(r"spring|insight|discovery", lowered):
        return "Spring Week", "🌱"
    if re.search(r"placement|industrial|year\s+in\s+industry|sandwich", lowered):
        return "Industrial Placement", "🏗️"
    return "Internship", "🆕"


# ---------------------------------------------------------------------------
# URL handling: board discovery and cross-source de-duplication
# ---------------------------------------------------------------------------

_TRACKING_PARAMS = re.compile(
    r"^(?:utm_.*|gh_src|lever-source|source|trid|dcr_ci|iis|stype|ref|src)$",
    re.IGNORECASE,
)


def canonical_url(url: str) -> str:
    """One spelling per posting, so a role found twice is alerted once."""
    if not url:
        return ""
    parsed = urlparse(url.strip())
    host = parsed.netloc.lower().removeprefix("www.")
    path = re.sub(r"/+$", "", parsed.path)
    query = parse_qs(parsed.query)
    # Greenhouse spells one job several ways.
    if "greenhouse.io" in host:
        match = re.search(r"/([^/]+)/jobs/(\d+)", path)
        if match:
            return f"greenhouse:{match.group(1).lower()}:{match.group(2)}"
        token = (query.get("token") or [""])[0]
        board = (query.get("for") or [""])[0]
        if token:
            return f"greenhouse:{board.lower()}:{token}"
    gh_jid = (query.get("gh_jid") or [""])[0]
    if gh_jid:
        return f"greenhouse:*:{gh_jid}"
    if "myworkdayjobs.com" in host:
        path = re.sub(r"^/[a-z]{2}-[A-Z]{2}(?=/)", "", parsed.path).rstrip("/")
        path = path.replace("/details/", "/job/")
        match = re.search(r"_([A-Za-z0-9-]+)$", path)
        if match:
            return f"workday:{host.split('.')[0]}:{match.group(1).lower()}"
    if "oraclecloud.com" in host:
        match = re.search(r"/job/(\d+)", path)
        if match:
            return f"oracle:{host.split('.')[0]}:{match.group(1)}"
    kept = sorted(
        (key, value)
        for key, values in query.items()
        if not _TRACKING_PARAMS.match(key)
        for value in values
    )
    query_text = "&".join(f"{key}={value}" for key, value in kept)
    return urlunparse(("https", host, path.lower(), "", query_text, ""))


def title_key(company: str, title: str) -> str:
    """Company and title, normalised, as a second de-duplication key."""
    def norm(text: str) -> str:
        return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()

    company_norm = re.sub(
        r"\b(?:ltd|limited|plc|inc|llc|group|uk|the)\b", " ", norm(company)
    )
    company_norm = re.sub(r"\s+", " ", company_norm).strip()
    return f"{company_norm}|{norm(title)}"


def job_keys(job: dict[str, Any]) -> set[str]:
    keys = set()
    link = canonical_url(job.get("link", ""))
    if link:
        keys.add("url:" + link)
    if job.get("company") and job.get("role"):
        keys.add("title:" + title_key(job["company"], job["role"]))
    return keys


def board_from_url(url: str, company: str = "") -> dict[str, str] | None:
    """Recognise an ATS board from any job or careers link on it."""
    if not url:
        return None
    parsed = urlparse(url.strip())
    host = parsed.netloc.lower()
    segments = [segment for segment in parsed.path.split("/") if segment]
    query = parse_qs(parsed.query)
    board: dict[str, str] | None = None

    if "greenhouse.io" in host:
        token = (query.get("for") or [""])[0]
        if not token and segments and segments[0] not in {"embed", "v1"}:
            token = segments[0]
        if token:
            board = {"ats": "greenhouse", "token": token.lower()}
    elif host.endswith("lever.co") and segments:
        region = "eu" if ".eu." in host else ""
        board = {"ats": "lever", "token": segments[0], "region": region}
    elif host == "jobs.ashbyhq.com" and segments:
        board = {"ats": "ashby", "token": segments[0]}
    elif host in {"jobs.smartrecruiters.com", "careers.smartrecruiters.com"} and segments:
        board = {"ats": "smartrecruiters", "token": segments[0]}
    elif host == "apply.workable.com" and segments and segments[0] not in {"api", "j"}:
        board = {"ats": "workable", "token": segments[0].lower()}
    elif host.endswith(".myworkdayjobs.com"):
        if segments and re.fullmatch(r"[a-z]{2}-[A-Z]{2}", segments[0]):
            segments = segments[1:]
        if segments and segments[0] not in {"wday", "job"}:
            board = {"ats": "workday", "host": host, "token": segments[0]}
    elif host.endswith(".oraclecloud.com") and "/sites/" in parsed.path:
        match = re.search(r"/sites/([^/]+)", parsed.path)
        if match:
            board = {"ats": "oracle", "host": host, "token": match.group(1)}

    if board is None:
        return None
    if company:
        board["company"] = company
    return board


def board_id(board: dict[str, str]) -> str:
    if board["ats"] in {"workday", "oracle"}:
        return f"{board['ats']}:{board['host']}:{board['token']}"
    return f"{board['ats']}:{board['token'].lower()}"


# ---------------------------------------------------------------------------
# Fetchers. Each returns raw postings normalised to:
#   {"id", "role", "company", "link", "location", "country", "posted"}
# where "posted" is a date or None. Filtering happens afterwards.
# ---------------------------------------------------------------------------


class BoardNotFound(Exception):
    """The board no longer exists at this ATS (HTTP 404)."""


class RateLimited(Exception):
    """The ATS asked us to slow down (HTTP 429 or an HTML block page)."""


_session = requests.Session()
_session.headers.update(HEADERS)


def _get_json(url: str, **kwargs: Any) -> Any:
    return _request_json("GET", url, **kwargs)


def _post_json(url: str, body: Any, **kwargs: Any) -> Any:
    return _request_json("POST", url, json=body, **kwargs)


def _request_json(method: str, url: str, **kwargs: Any) -> Any:
    response = _session.request(method, url, timeout=TIMEOUT, **kwargs)
    if response.status_code == 404:
        raise BoardNotFound(url)
    if response.status_code == 429:
        raise RateLimited(url)
    response.raise_for_status()
    try:
        return response.json()
    except ValueError as exc:
        if "<html" in response.text[:500].lower():
            raise RateLimited(url) from exc
        raise


def _iso_date(value: Any) -> date | None:
    if isinstance(value, (int, float)) and value > 0:
        seconds = value / 1000 if value > 10**11 else value
        return datetime.fromtimestamp(seconds, tz=timezone.utc).date()
    if isinstance(value, str) and re.match(r"^\d{4}-\d{2}-\d{2}", value):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def fetch_greenhouse(board: dict[str, str]) -> list[dict[str, Any]]:
    data = _get_json(f"https://boards-api.greenhouse.io/v1/boards/{board['token']}/jobs")
    company = board.get("company") or board["token"]
    return [
        {
            "id": f"greenhouse_{board['token']}_{job['id']}",
            "role": job.get("title") or "",
            "company": company,
            "link": job.get("absolute_url") or "",
            "location": (job.get("location") or {}).get("name") or "",
            "country": "",
            "posted": _iso_date(job.get("first_published") or job.get("updated_at")),
        }
        for job in data.get("jobs", [])
        if isinstance(job, dict) and job.get("id")
    ]


def fetch_lever(board: dict[str, str]) -> list[dict[str, Any]]:
    host = "api.eu.lever.co" if board.get("region") == "eu" else "api.lever.co"
    data = _get_json(f"https://{host}/v0/postings/{board['token']}?mode=json")
    company = board.get("company") or board["token"]
    postings = []
    for job in data if isinstance(data, list) else []:
        categories = job.get("categories") or {}
        locations = categories.get("allLocations") or [categories.get("location") or ""]
        postings.append(
            {
                "id": f"lever_{board['token']}_{job.get('id')}",
                "role": job.get("text") or "",
                "company": company,
                "link": job.get("hostedUrl") or "",
                "location": "; ".join(str(loc) for loc in locations if loc),
                "country": job.get("country") or "",
                "posted": _iso_date(job.get("createdAt")),
                "extra": categories.get("commitment") or "",
            }
        )
    return postings


def fetch_ashby(board: dict[str, str]) -> list[dict[str, Any]]:
    data = _get_json(f"https://api.ashbyhq.com/posting-api/job-board/{board['token']}")
    company = board.get("company") or board["token"]
    postings = []
    for job in data.get("jobs", []):
        if job.get("isListed") is False:
            continue
        locations = [job.get("location") or ""]
        countries = []
        address = ((job.get("address") or {}).get("postalAddress") or {})
        countries.append(address.get("addressCountry") or "")
        for extra in job.get("secondaryLocations") or []:
            locations.append(extra.get("location") or "")
            extra_address = ((extra.get("address") or {}).get("postalAddress") or {})
            countries.append(extra_address.get("addressCountry") or "")
        uk_country = next((c for c in countries if c and is_uk("", c)), "")
        postings.append(
            {
                "id": f"ashby_{board['token']}_{job.get('id')}",
                "role": job.get("title") or "",
                "company": company,
                "link": job.get("jobUrl") or "",
                "location": "; ".join(loc for loc in locations if loc),
                "country": uk_country,
                "posted": _iso_date(job.get("publishedAt")),
                "extra": job.get("employmentType") or "",
            }
        )
    return postings


def fetch_smartrecruiters(board: dict[str, str]) -> list[dict[str, Any]]:
    company = board.get("company") or board["token"]
    postings = []
    offset = 0
    while offset < 500:
        data = _get_json(
            f"https://api.smartrecruiters.com/v1/companies/{board['token']}/postings",
            params={"country": "gb", "limit": 100, "offset": offset},
        )
        content = data.get("content") or []
        for job in content:
            location = job.get("location") or {}
            postings.append(
                {
                    "id": f"smartrecruiters_{board['token']}_{job.get('id')}",
                    "role": job.get("name") or "",
                    "company": (job.get("company") or {}).get("name") or company,
                    "link": f"https://jobs.smartrecruiters.com/{board['token']}/{job.get('id')}",
                    "location": location.get("fullLocation") or location.get("city") or "",
                    "country": location.get("country") or "",
                    "posted": _iso_date(job.get("releasedDate")),
                }
            )
        offset += len(content)
        if not content or offset >= int(data.get("totalFound") or 0):
            break
    return postings


def fetch_workable(board: dict[str, str]) -> list[dict[str, Any]]:
    company = board.get("company") or board["token"]
    postings = []
    body: dict[str, Any] = {"query": "", "location": [], "department": [],
                            "worktype": [], "remote": []}
    for _ in range(10):
        data = _post_json(
            f"https://apply.workable.com/api/v3/accounts/{board['token']}/jobs", body
        )
        for job in data.get("results") or []:
            locations = job.get("locations") or [job.get("location") or {}]
            country = next(
                (loc.get("countryCode") or "" for loc in locations
                 if (loc.get("countryCode") or "").lower() in _UK_COUNTRY_CODES),
                (locations[0].get("countryCode") or "") if locations else "",
            )
            postings.append(
                {
                    "id": f"workable_{board['token']}_{job.get('shortcode')}",
                    "role": job.get("title") or "",
                    "company": company,
                    "link": f"https://apply.workable.com/{board['token']}/j/{job.get('shortcode')}/",
                    "location": "; ".join(
                        ", ".join(filter(None, (loc.get("city"), loc.get("country"))))
                        for loc in locations
                    ),
                    "country": country,
                    "posted": _iso_date(job.get("published")),
                }
            )
        token = data.get("nextPage")
        if not token:
            break
        body["token"] = token
    return postings


def fetch_oracle(board: dict[str, str]) -> list[dict[str, Any]]:
    host, site = board["host"], board["token"]
    company = board.get("company") or host.split(".")[0]
    finder = f"findReqs;siteNumber={site},limit=100,sortBy=POSTING_DATES_DESC"
    data = _get_json(
        f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions",
        params={"onlyData": "true", "expand": "requisitionList.secondaryLocations",
                "finder": finder},
    )
    items = data.get("items") or [{}]
    postings = []
    for job in items[0].get("requisitionList") or []:
        locations = [job.get("PrimaryLocation") or ""]
        locations += [loc.get("Name") or "" for loc in job.get("secondaryLocations") or []]
        postings.append(
            {
                "id": f"oracle_{host.split('.')[0]}_{site}_{job.get('Id')}",
                "role": job.get("Title") or "",
                "company": company,
                "link": f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{job.get('Id')}",
                "location": "; ".join(loc for loc in locations if loc),
                "country": job.get("PrimaryLocationCountry") or "",
                "posted": _iso_date(job.get("PostedDate")),
            }
        )
    return postings


def _workday_posted(text: str, today: date) -> date | None:
    lowered = (text or "").lower()
    if "today" in lowered:
        return today
    if "yesterday" in lowered:
        return today - timedelta(days=1)
    match = re.search(r"(\d+)\+?\s+days?", lowered)
    if match:
        return today - timedelta(days=int(match.group(1)))
    return None


def fetch_workday(board: dict[str, str]) -> list[dict[str, Any]]:
    host, site = board["host"], board["token"]
    tenant = host.split(".")[0]
    company = board.get("company") or tenant
    today = datetime.now(timezone.utc).date()
    postings = []
    for page in range(WORKDAY_PAGES):
        if page:
            time.sleep(1)
        data = _post_json(
            f"https://{host}/wday/cxs/{tenant}/{site}/jobs",
            {"appliedFacets": {}, "limit": 20, "offset": page * 20, "searchText": ""},
        )
        jobs = data.get("jobPostings") or []
        for job in jobs:
            path = job.get("externalPath") or ""
            # The first path segment is the primary location, even when the
            # summary only says "3 Locations".
            path_location = path.split("/")[2].replace("-", " ") if path.count("/") >= 2 else ""
            postings.append(
                {
                    "id": f"workday_{tenant}_{site}_{(job.get('bulletFields') or [path])[0]}",
                    "role": job.get("title") or "",
                    "company": company,
                    "link": f"https://{host}/en-US/{site}{path}",
                    "location": f"{job.get('locationsText') or ''}; {path_location}",
                    "country": "",
                    "posted": _workday_posted(job.get("postedOn") or "", today),
                }
            )
        if len(jobs) < 20:
            break
    return postings


FETCHERS: dict[str, Callable[[dict[str, str]], list[dict[str, Any]]]] = {
    "greenhouse": fetch_greenhouse,
    "lever": fetch_lever,
    "ashby": fetch_ashby,
    "smartrecruiters": fetch_smartrecruiters,
    "workable": fetch_workable,
    "oracle": fetch_oracle,
    "workday": fetch_workday,
}
# Seconds between boards on the same ATS, to stay polite.
ATS_DELAY = {"workday": 2.0, "oracle": 1.0, "workable": 2.0}
DEFAULT_ATS_DELAY = 0.4
RATE_LIMIT_BACKOFF = 15.0


def fetch_simplify() -> list[dict[str, Any]]:
    """UK rows of SimplifyJobs' open internship list."""
    data = _get_json(SIMPLIFY_LISTINGS_URL)
    postings = []
    for row in data if isinstance(data, list) else []:
        if not row.get("active") or row.get("is_visible") is False:
            continue
        locations = "; ".join(str(loc) for loc in row.get("locations") or [])
        if not is_uk(locations):
            continue
        postings.append(
            {
                "id": f"simplify_{row.get('id')}",
                "role": row.get("title") or "",
                "company": row.get("company_name") or "",
                "link": row.get("url") or "",
                "location": locations,
                "country": "",
                "posted": _iso_date(row.get("date_posted")),
                "student": True,
                "tech": True,
            }
        )
    return postings


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------


def load_state(path: str = SOURCES_STATE_FILE) -> dict[str, Any]:
    state: dict[str, Any] = {}
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                state = json.load(fh)
        except (OSError, ValueError) as exc:
            print(f"WARNING: could not read {path}: {exc}")
            state = {}
    state.setdefault("boards", {})
    state.setdefault("seen", [])
    state.setdefault("simplify_baselined", False)
    # sent_keys maps each alert's link and title keys to the day it was sent.
    # Keys expire, so next year's role with the same title is still news.
    keys = state.get("sent_keys") or {}
    if isinstance(keys, list):
        today = datetime.now(timezone.utc).date().isoformat()
        keys = {key: today for key in keys}
    cutoff = (datetime.now(timezone.utc).date() - timedelta(days=SENT_KEY_DAYS)).isoformat()
    state["sent_keys"] = {key: day for key, day in keys.items() if day >= cutoff}
    return state


def remember(sent_keys: dict[str, str], job: dict[str, Any]) -> None:
    """Record a sent job's keys with today's date."""
    today = datetime.now(timezone.utc).date().isoformat()
    for key in job_keys(job):
        sent_keys.setdefault(key, today)


def save_state(state: dict[str, Any], path: str = SOURCES_STATE_FILE) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=1, sort_keys=True)
        fh.write("\n")


def discover_boards(state: dict[str, Any], links: Iterable[tuple[str, str]]) -> int:
    """Add every ATS board seen in (url, company) pairs. Returns how many are new."""
    added = 0
    for url, company in links:
        board = board_from_url(url, company)
        if board is None:
            continue
        key = board_id(board)
        if key in state["boards"]:
            continue
        board["origin"] = "trackr"
        board["added"] = datetime.now(timezone.utc).date().isoformat()
        state["boards"][key] = board
        added += 1
    return added


# ---------------------------------------------------------------------------
# Collection
# ---------------------------------------------------------------------------


def _wanted(posting: dict[str, Any]) -> bool:
    title = posting.get("role") or ""
    # Simplify rows are all internships in tech categories, but the list also
    # carries apprenticeships, PhD roles and some business roles.
    if _not_student_role(title):
        return False
    student = posting.get("student") or is_student_role(
        f"{title} {posting.get('extra') or ''}"
    )
    if posting.get("tech"):
        tech = is_tech_role(title) or not _NON_TECH_DISCIPLINE.search(title)
    else:
        tech = is_tech_role(title)
    return bool(student and tech and is_uk(posting.get("location") or "", posting.get("country") or ""))


def _to_job(posting: dict[str, Any], source: str) -> dict[str, str]:
    label, emoji = role_kind(posting["role"])
    posted = posting.get("posted")
    return {
        "id": posting["id"],
        "role": posting["role"].strip(),
        "company": posting["company"],
        "link": posting["link"],
        "label": label,
        "emoji": emoji,
        "opening_date": posted.isoformat() if posted else "",
        "location": posting.get("location") or "",
        "source": source,
    }


def _poll_family(
    ats: str, boards: list[tuple[str, dict[str, Any]]]
) -> list[tuple[str, list[dict[str, Any]] | None, str]]:
    """Poll every board on one ATS, sequentially. Returns (board key, postings, error)."""
    results = []
    rate_limited = 0
    for index, (key, board) in enumerate(boards):
        if rate_limited >= 2:
            results.append((key, None, "skipped: ATS rate-limited this run"))
            continue
        if index:
            time.sleep(ATS_DELAY.get(ats, DEFAULT_ATS_DELAY))
        try:
            try:
                postings = FETCHERS[ats](board)
            except RateLimited:
                # Back off once before counting it; a short burst limit
                # usually clears within seconds.
                time.sleep(RATE_LIMIT_BACKOFF)
                postings = FETCHERS[ats](board)
            results.append((key, postings, ""))
            rate_limited = 0
        except BoardNotFound:
            results.append((key, None, "not found"))
        except RateLimited:
            rate_limited += 1
            results.append((key, None, "rate-limited"))
        except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError) as exc:
            results.append((key, None, f"error: {type(exc).__name__}: {str(exc)[:120]}"))
    return results


def collect(
    state: dict[str, Any], today: date | None = None
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Poll every board and Simplify.

    Returns (fresh, backlog): fresh roles to alert one by one, and roles from
    boards polled for the first time, for one catch-up digest. Both exclude
    anything already in state["seen"]. Baselined boards are recorded in state.
    """
    today = today or datetime.now(timezone.utc).date()
    seen = set(state["seen"])
    fresh: list[dict[str, str]] = []
    backlog: list[dict[str, str]] = []
    silent: list[str] = []

    def sort_posting(posting: dict[str, Any], source: str, baseline: bool) -> None:
        if posting["id"] in seen or not posting.get("role") or not posting.get("link"):
            return
        if not _wanted(posting):
            return
        posted = posting.get("posted")
        age = (today - posted).days if posted else None
        if baseline:
            if age is None or age <= BASELINE_DIGEST_DAYS:
                backlog.append(_to_job(posting, source))
            else:
                silent.append(posting["id"])
        elif age is not None and age > STALE_DAYS:
            silent.append(posting["id"])
        else:
            fresh.append(_to_job(posting, source))

    families: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    for key, board in state["boards"].items():
        if board.get("disabled") or board.get("ats") not in FETCHERS:
            continue
        families.setdefault(board["ats"], []).append((key, board))

    with ThreadPoolExecutor(max_workers=max(1, len(families))) as pool:
        futures = [pool.submit(_poll_family, ats, boards) for ats, boards in families.items()]
        results = [result for future in futures for result in future.result()]

    ok = failed = 0
    for key, postings, error in results:
        board = state["boards"][key]
        if postings is None:
            failed += 1
            if error == "not found":
                board["not_found_runs"] = int(board.get("not_found_runs") or 0) + 1
                if board["not_found_runs"] >= MAX_NOT_FOUND_RUNS:
                    board["disabled"] = "not found"
            print(f"  direct {key}: {error}")
            continue
        ok += 1
        board.pop("not_found_runs", None)
        baseline = not board.get("baselined")
        for posting in postings:
            sort_posting(posting, board["ats"], baseline)
        if baseline:
            board["baselined"] = today.isoformat()

    print(f"Direct boards: {ok} polled, {failed} failed, of {len(state['boards'])} known.")

    try:
        simplify = fetch_simplify()
    except (requests.RequestException, ValueError, BoardNotFound, RateLimited) as exc:
        print(f"WARNING: Simplify list unavailable: {exc}")
    else:
        baseline = not state.get("simplify_baselined")
        for posting in simplify:
            sort_posting(posting, "simplify", baseline)
        if baseline:
            state["simplify_baselined"] = today.isoformat()
        print(f"Simplify: {len(simplify)} UK listings checked.")

    state["seen"] = sorted(seen.union(silent))
    return _dedupe(fresh), _dedupe(backlog)


def _dedupe(jobs: list[dict[str, str]]) -> list[dict[str, str]]:
    kept, keys = [], set()
    for job in jobs:
        these = job_keys(job)
        if these & keys:
            continue
        keys |= these
        kept.append(job)
    return kept


# ---------------------------------------------------------------------------
# CLI: find a company's board by trying its slug on each ATS
# ---------------------------------------------------------------------------


def probe(slug: str) -> list[dict[str, str]]:
    found = []
    candidates = [
        {"ats": "greenhouse", "token": slug.lower()},
        {"ats": "lever", "token": slug, "region": ""},
        {"ats": "lever", "token": slug, "region": "eu"},
        {"ats": "ashby", "token": slug},
        {"ats": "workable", "token": slug.lower()},
        {"ats": "smartrecruiters", "token": slug},
    ]
    for board in candidates:
        try:
            postings = FETCHERS[board["ats"]](board)
        except (BoardNotFound, RateLimited, requests.RequestException, ValueError,
                KeyError, TypeError, AttributeError):
            continue
        # SmartRecruiters and Workable answer every slug with an empty list;
        # an empty list proves nothing.
        if board["ats"] in {"smartrecruiters", "workable"} and not postings:
            continue
        found.append({**board, "postings": str(len(postings))})
        time.sleep(0.3)
    return found


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "probe":
        state = load_state()
        for slug in [arg for arg in sys.argv[2:] if not arg.startswith("--")]:
            hits = probe(slug)
            if not hits:
                print(f"{slug}: no board found")
            for hit in hits:
                count = hit.pop("postings")
                hit.update({"company": slug, "origin": "manual"})
                key = board_id(hit)
                print(f"{slug}: {key} ({count} postings)")
                if "--add" in sys.argv and key not in state["boards"]:
                    state["boards"][key] = hit
        if "--add" in sys.argv:
            save_state(state)
    else:
        print("usage: python sources.py probe <slug> [<slug> ...] [--add]")
