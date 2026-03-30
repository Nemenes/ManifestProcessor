from __future__ import annotations

import json
import time
from pathlib import Path
import requests
import shutil
import random

# ===================== CONFIG =====================
BASE_DETAIL_API = "https://www.techliquidators.com/api/detail/"
BASE_PRIME_URL = "https://www.techliquidators.com/"

ROOT = Path("TechLiquidators Listings")
NEWEST = ROOT / "Newest" / "history_ids.txt"
OLDER = ROOT / "Older" / "wayback_listings.txt"

OUTPUT_JSON = Path("id_list.json")

OLDER_ROOT = ROOT / "Older"
ALL_DIR = OLDER_ROOT / "All"
SOLD_DIR = OLDER_ROOT / "Sold"
LIVE_DIR = OLDER_ROOT / "Live"

CONNECT_TIMEOUT = 10
READ_TIMEOUT = 30
DELAY_RANGE = (0.05, 0.15)
MAX_RETRIES = 3

# ===================== SESSION =====================
def create_session():
    s = requests.Session()
    s.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
        "x-requested-with": "XMLHttpRequest",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
        "apiversion": "5",
        "Connection": "close",
    })
    return s


session = create_session()


def prime_session():
    """Prime homepage once"""
    print("[SESSION] Priming homepage...")

    r = session.get(
        BASE_PRIME_URL,
        timeout=(CONNECT_TIMEOUT, READ_TIMEOUT)
    )

    if r.status_code != 200:
        raise Exception(f"Session prime failed: {r.status_code}")

    print("[SESSION] Ready")


# ===================== STATS =====================
stats = {
    "ok": 0,
    "failed": 0,
    "rate_limited": 0,
    "skipped": 0
}


# ===================== ID BUILD =====================
def parse_line(line):
    line = line.strip()
    if not line:
        return None
    if " | " in line:
        _id, url = line.split(" | ", 1)
        return _id.strip(), url.strip()
    return line.strip(), None


def load_file(path):
    data = {}
    if not path.exists():
        return data

    for line in path.read_text(encoding="utf-8").splitlines():
        parsed = parse_line(line)
        if not parsed:
            continue
        _id, url = parsed
        if _id not in data or (data[_id] is None and url):
            data[_id] = url
    return data


def build_id_list():
    combined = {}
    combined.update(load_file(NEWEST))
    combined.update(load_file(OLDER))

    output = [{"id": i, "url": u} for i, u in sorted(combined.items())]
    OUTPUT_JSON.write_text(json.dumps(output, indent=2), encoding="utf-8")

    print(f"[ID LIST] Built {len(output)} IDs")
    return output


# ===================== RESUME =====================
def get_existing_ids():
    if not ALL_DIR.exists():
        return set()
    return {d.name for d in ALL_DIR.rglob("*") if d.is_dir() and len(d.name) > 5}


# ===================== HTTP =====================
def fetch_detail(_id):
    url = BASE_DETAIL_API + _id

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            headers = {
                "accept": "application/json",
                "x-requested-with": "XMLHttpRequest",
                "referer": f"https://www.techliquidators.com/detail/{_id}",
                "User-Agent": session.headers["User-Agent"],
                "apiversion": "5",
            }

            print(f"[FETCH] {_id} (attempt {attempt})")

            r = session.get(
                url,
                headers=headers,
                timeout=(CONNECT_TIMEOUT, READ_TIMEOUT)
            )

            if r.status_code == 200:
                data = r.json()

                if "auction" in data:
                    print(f"[OK] {_id} → auction present")
                else:
                    print(f"[WARN] {_id} → NO auction")

                time.sleep(random.uniform(*DELAY_RANGE))
                return data

            elif r.status_code == 404:
                print(f"[404] {_id} → does not exist")
                return None

            elif r.status_code == 429:
                stats["rate_limited"] += 1
                wait = float(r.headers.get("Retry-After", 2))
                print(f"[429] waiting {wait}s")
                time.sleep(wait)
                continue

            else:
                print(f"[HTTP {r.status_code}] {_id}")

        except Exception as e:
            print(f"[ERROR] {_id} → {e}")

        time.sleep(2 * attempt)

    return None


# ===================== EXTRACTION =====================
def extract_condition(detail):
    try:
        return detail["condition_detail"]["title"].replace("/", "-").strip()
    except:
        return "Unknown"


def extract_category(detail):
    try:
        top = detail.get("top_categories", {})

        msrp = top.get("msrp")
        if isinstance(msrp, list) and msrp:
            return msrp[0]["name"].replace("/", "-").strip()

        qty = top.get("qty")
        if isinstance(qty, list) and qty:
            return qty[0]["name"].replace("/", "-").strip()

    except:
        pass

    return "Unknown"


# ===================== PROCESS =====================
def process_ids(data):
    for item in data:
        _id = item["id"]

        detail = fetch_detail(_id)

        if not detail:
            stats["failed"] += 1
            continue

        category = extract_category(detail)
        condition = extract_condition(detail)

        base_dir = ALL_DIR / category / condition / _id
        base_dir.mkdir(parents=True, exist_ok=True)

        (base_dir / f"{_id}_detail.json").write_text(
            json.dumps(detail, indent=2), encoding="utf-8"
        )

        auction = detail.get("auction")

        if isinstance(auction, dict):
            winbid = auction.get("winning_bid_amount_cents")
            has_winbid = isinstance(winbid, (int, float)) and winbid > 0

            filename = "auction_WINBID.json" if has_winbid else "auction.json"

            (base_dir / filename).write_text(
                json.dumps(auction, indent=2), encoding="utf-8"
            )

            print(f"[AUCTION SAVED] {_id} → {filename}")
        else:
            print(f"[NO AUCTION FILE] {_id}")

        active = detail.get("active_auction")

        if active is True:
            shutil.copytree(base_dir, LIVE_DIR / category / condition / _id, dirs_exist_ok=True)
            print(f"[LIVE] {_id}")

        elif active is False:
            shutil.copytree(base_dir, SOLD_DIR / category / condition / _id, dirs_exist_ok=True)
            print(f"[SOLD] {_id}")

        stats["ok"] += 1


# ===================== MAIN =====================
def main():
    ALL_DIR.mkdir(parents=True, exist_ok=True)
    SOLD_DIR.mkdir(parents=True, exist_ok=True)
    LIVE_DIR.mkdir(parents=True, exist_ok=True)

    prime_session()  # ✅ ONLY ONCE HERE

    data = build_id_list()

    existing = get_existing_ids()
    filtered = [d for d in data if d["id"] not in existing]

    stats["skipped"] = len(data) - len(filtered)
    print(f"[RESUME] Skipped {stats['skipped']} IDs")

    process_ids(filtered)

    print("\n===== DONE =====")
    print(json.dumps(stats, indent=2))


if __name__ == "__main__":
    main()