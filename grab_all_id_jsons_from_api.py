from __future__ import annotations

import json
import time
from pathlib import Path
import requests
import shutil
import random

# ===================== CONFIG =====================
BASE_DETAIL_API = "https://www.techliquidators.com/api/detail/"
BASE_MATCH_API = "https://www.techliquidators.com/api/listing_matches/"

ROOT = Path("TechLiquidators Listings")
NEWEST = ROOT / "Newest" / "history_ids.txt"
OLDER = ROOT / "Older" / "wayback_listings.txt"

OUTPUT_JSON = Path("id_list.json")

OLDER_ROOT = ROOT / "Older"
ALL_DIR = OLDER_ROOT / "All"
SOLD_DIR = OLDER_ROOT / "Sold"
LIVE_DIR = OLDER_ROOT / "Live"
ERROR_DIR = OLDER_ROOT / "Errors"

TIMEOUT = 20
DELAY_RANGE = (0.05, 0.15)

HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept": "application/json, text/plain, */*",
}

stats = {
    "ok": 0,
    "partial": 0,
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

    print(f"[ID LIST] {len(output)} IDs built")
    return output


# ===================== RESUME =====================
def get_existing_ids():
    if not ALL_DIR.exists():
        return set()
    return {d.name for d in ALL_DIR.rglob("*") if d.is_dir() and len(d.name) > 5}


# ===================== HTTP =====================
def fetch_json(url):
    try:
        r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)

        if r.status_code == 200:
            time.sleep(random.uniform(*DELAY_RANGE))
            return r.json()

        if r.status_code == 429:
            stats["rate_limited"] += 1

        return None

    except Exception:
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

        # prefer MSRP
        msrp = top.get("msrp")
        if isinstance(msrp, list) and msrp:
            return msrp[0]["name"].replace("/", "-").strip()

        # fallback to qty
        qty = top.get("qty")
        if isinstance(qty, list) and qty:
            return qty[0]["name"].replace("/", "-").strip()

    except:
        pass

    return "Unknown"


# ===================== NORMALIZE =====================
def normalize(_id, detail, match):
    return {
        "id": _id,
        "status": (
            (detail or {}).get("status")
            or (detail or {}).get("item", {}).get("status")
            or (match or {}).get("status")
        ),
        "winning_bid_amount_cents": (
            (detail or {}).get("winning_bid_amount_cents")
            or (detail or {}).get("item", {}).get("winning_bid_amount_cents")
        ),
        "category": extract_category(detail),
        "condition": extract_condition(detail),
        "auction": (
            (detail or {}).get("auction")
            or (detail or {}).get("item", {}).get("auction")
        ),
        "raw": {
            "detail": detail,
            "listing_match": match
        }
    }


# ===================== PROCESS =====================
def process_ids(data):
    for item in data:
        _id = item["id"]

        detail = fetch_json(BASE_DETAIL_API + _id)
        match = fetch_json(BASE_MATCH_API + _id)

        if not detail and not match:
            stats["failed"] += 1
            continue

        merged = normalize(_id, detail, match)

        base_dir = ALL_DIR / "_master" / _id
        base_dir.mkdir(parents=True, exist_ok=True)

        (base_dir / f"{_id}_merged.json").write_text(
            json.dumps(merged, indent=2), encoding="utf-8"
        )

        category = merged["category"]
        condition = merged["condition"]
        status = merged["status"]

        target_all = ALL_DIR / category / condition / _id
        shutil.copytree(base_dir, target_all, dirs_exist_ok=True)

        if status == "sold":
            shutil.copytree(base_dir, SOLD_DIR / category / condition / _id, dirs_exist_ok=True)

        elif status == "active":
            shutil.copytree(base_dir, LIVE_DIR / category / condition / _id, dirs_exist_ok=True)

        if detail and match:
            stats["ok"] += 1
        else:
            stats["partial"] += 1


# ===================== MAIN =====================
def main():
    ALL_DIR.mkdir(parents=True, exist_ok=True)
    SOLD_DIR.mkdir(parents=True, exist_ok=True)
    LIVE_DIR.mkdir(parents=True, exist_ok=True)
    ERROR_DIR.mkdir(parents=True, exist_ok=True)

    data = build_id_list()

    existing = get_existing_ids()
    filtered = [d for d in data if d["id"] not in existing]

    stats["skipped"] = len(data) - len(filtered)
    print(f"[RESUME] Skipped {stats['skipped']}")

    process_ids(filtered)

    print("\n===== DONE =====")
    print(json.dumps(stats, indent=2))


if __name__ == "__main__":
    main()