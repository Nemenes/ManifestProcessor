import json
import time
import argparse
import inspect
import hashlib
from pathlib import Path
from functools import lru_cache
from datetime import datetime

# ============================================================
# DATA ACCESS FOR FORMULAS (USE THIS TO BUILD LOGIC)
# ============================================================
# --- LISTING ACCESS ---
# l                         -> single listing object
# Example: l = L(0)
# detail(l)                 -> full _detail.json for listing
# Example: detail(l)["title"]
# items(l)                  -> raw manifest items (unstructured)
# Example: items(l)[0]
# normalized_items(l)       -> standardized item objects
# Example: normalized_items(l)[0]["value"]
# normalized_listing(l)     -> standardized listing-level data
# Example: normalized_listing(l)["brand"]
# ------------------------------------------------------------
# --- LISTING-LEVEL DATA ---
# price(l)                  -> current listing price ($)
# Example: price(l)
# final_price(l)            -> final sale price if sold ($ or None)
# Example: final_price(l)
# msrp(l)                   -> total estimated value of listing ($)
# Example: msrp(l)
# qty(l)                    -> total quantity of items
# Example: qty(l)
# watchers(l)               -> number of watchers
# Example: watchers(l)
# bids(l)                   -> number of bids
# Example: bids(l)
# ------------------------------------------------------------
# --- RAW DETAIL ACCESS (FULL CONTROL) ---
# get(detail(l), ...)       -> safe nested access
# Example: get(detail(l), "auction", "current_price_cents")
# detail(l)["manifest"]
# detail(l)["top_products"]
# detail(l)["top_categories"]
# detail(l)["condition_detail"]
# Use this when helper functions don’t expose what you need
# ------------------------------------------------------------
# --- ITEM-LEVEL DATA (RAW) ---
# items(l) returns list of item dicts
# Example:
# for item in items(l):
#     item["extended_msrp_cents"]
#     item["quantity"]
#     item["name"] / "title"
# ------------------------------------------------------------
# --- ITEM-LEVEL DATA (NORMALIZED) ---
# normalized_items(l) returns list of:
# {
#   "name"     -> item name/title
#   "value"    -> item value (cents)
#   "qty"      -> quantity
#   "brand"    -> item brand (if available)
#   "category" -> item category (if available)
#   "raw"      -> original item dict
# }
# Example:
# for item in normalized_items(l):
#     item["name"]
#     item["value"]
#     item["qty"]
# ------------------------------------------------------------
# --- LISTING-LEVEL DATA (NORMALIZED) ---
# normalized_listing(l) returns:
# {
#   "brand"     -> primary brand
#   "category"  -> primary category
#   "condition" -> condition string
#   "title"     -> listing title
#   "raw"       -> full detail json
# }
# Example:
# n = normalized_listing(l)
# n["brand"]
# n["category"]
# ------------------------------------------------------------
# --- COMMON PATTERNS ---
# Loop items:
# for item in normalized_items(l)
# Total value:
# sum(i["value"] for i in normalized_items(l))
# Access first item:
# normalized_items(l)[0]["name"]
# ------------------------------------------------------------
# --- FORMULA EXAMPLES (STRUCTURE ONLY) ---
# def my_formula(l):
#     return msrp(l) / price(l)
# def item_based(l):
#     return sum(i["value"] for i in normalized_items(l))
# def brand_filter(l):
#     return normalized_listing(l)["brand"] == "Apple"
# ------------------------------------------------------------
# --- EXTERNAL DATA (IMPORTANT) ---
# Combine with APIs:
# for item in normalized_items(l):
#     name = item["name"]
#     brand = item["brand"]
#     → send to API (eBay, etc.)
# Then combine with:
# price(l), qty(l), etc.
# ------------------------------------------------------------
# --- SUMMARY ---
# detail(l)             = everything
# items(l)              = raw item data
# normalized_items(l)   = clean item data (USE THIS)
# normalized_listing(l)= clean listing data
# Build all formulas from these
# ============================================================

# ================= CONFIG =================

TOC_FILE = Path("../db_toc.json")
OUTPUT_FILE = Path("toc_sorted.json")
BASE_DB = Path("../TechLiquidators Listings/History_All_JSON")

ESTIMATES_DIR = Path("estimates")
ACCURACY_DIR = Path("accuracy")

REFRESH_SECONDS = 120

ESTIMATES_DIR.mkdir(exist_ok=True)
ACCURACY_DIR.mkdir(exist_ok=True)

LAST_HASH = None
PREV_RANKINGS = {}

# ================= LOAD =================

def load_toc():
    return json.loads(TOC_FILE.read_text())

# ================= CORE =================

def base_path(l):
    for key in ["All", "Live", "Sold"]:
        if key in l.get("paths", {}):
            return BASE_DB / l["paths"][key]
    return None

@lru_cache(maxsize=None)
def load_json_cached(path_str):
    try:
        return json.loads(Path(path_str).read_text())
    except:
        return {}

def detail(l):
    bp = base_path(l)
    if not bp:
        return {}
    return load_json_cached(str(bp / f"{l['id']}_detail.json"))

def items(l):
    return detail(l).get("manifest", [])

# ================= NORMALIZATION =================

def normalize_item(x):
    return {
        "name": (
            x.get("title")
            or x.get("name")
            or x.get("product_name")
            or "Unknown"
        ),
        "value": (
            x.get("extended_msrp_cents")
            or x.get("msrp_cents")
            or x.get("price_cents")
            or 0
        ),
        "qty": x.get("quantity") or 1,
        "brand": x.get("brand"),
        "category": x.get("category"),
        "raw": x
    }

def normalized_items(l):
    return [normalize_item(x) for x in items(l)]

def normalized_listing(l):
    d = detail(l)
    return {
        "brand": (d.get("top_brands") or [None])[0],
        "category": (d.get("top_categories") or [None])[0],
        "condition": d.get("condition_detail"),
        "title": d.get("title"),
        "raw": d
    }

# ================= HELPERS =================

def get(d, *keys, default=0):
    for k in keys:
        if not isinstance(d, dict):
            return default
        d = d.get(k)
    return d if d is not None else default

def price(l): return get(detail(l), "auction", "current_price_cents") / 100

def final_price(l):
    d = detail(l)
    if d.get("status") == "sold":
        return (
            get(d, "auction", "winning_bid_amount_cents")
            or get(d, "auction", "current_price_cents")
        ) / 100
    return None

def msrp(l):
    d = detail(l)

    val = get(d, "extended_msrp_cents")
    if val:
        return val / 100

    return sum(i["value"] for i in normalized_items(l)) / 100

def qty(l): return get(detail(l), "total_quantity") or len(items(l)) or 1
def watchers(l): return get(detail(l), "total_watchers")
def bids(l): return len(get(detail(l), "auction", "bids", default=[]))

# ================= FORMULAS =================

def deal_score(l):
    p = price(l)
    return msrp(l) / p if p else 0

def sniper_score(l):
    return deal_score(l) * (1 + len(items(l)) / 50)

FORMULAS = {
    "deal_score": deal_score,
    "sniper_score": sniper_score,
}

# ================= FUTURE BUY SIGNAL =================

def detect_buy_signal(l):
    return False

# ================= ENGINE =================

def compute_listing(l):
    results = []
    for name, fn in FORMULAS.items():
        try:
            score = fn(l)
        except:
            score = 0
        results.append({"name": name, "score": score})
    return results

def build_output(toc):
    new = {}
    for key, l in toc["listings"].items():
        entry = dict(l)
        entry["Formulas"] = compute_listing(l)
        entry["_meta"] = {
            "price": price(l),
            "msrp": msrp(l),
            "qty": qty(l),
            "watchers": watchers(l),
            "bids": bids(l),
            "final_price": final_price(l),
            "timestamp": datetime.now().isoformat()
        }
        new[key] = entry
    return {"listings": new}

# ================= SORT =================

def get_score(l, name):
    for f in l["Formulas"]:
        if f["name"] == name:
            return f["score"]
    return 0

def sort_by(toc, formula_name):
    return sorted(
        toc["listings"].values(),
        key=lambda l: get_score(l, formula_name),
        reverse=True
    )

# ================= MOVERS =================

def detect_movers(sorted_list):
    global PREV_RANKINGS
    movers = []
    current = {}

    for idx, l in enumerate(sorted_list):
        current[l["id"]] = idx

        if l["id"] in PREV_RANKINGS:
            prev = PREV_RANKINGS[l["id"]]
            diff = prev - idx

            if diff >= 5:
                movers.append((l["id"], prev + 1, idx + 1))

    PREV_RANKINGS = current
    return movers

# ================= SAVE =================

def save_latest(toc_sorted):
    OUTPUT_FILE.write_text(json.dumps(toc_sorted, indent=2))

def save_snapshot(toc_sorted):
    timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    snapshot = {
        "timestamp": timestamp,
        "data": toc_sorted,
        "formulas": {
            name: inspect.getsource(fn)
            for name, fn in FORMULAS.items()
        }
    }
    (ESTIMATES_DIR / f"{timestamp}.json").write_text(json.dumps(snapshot, indent=2))

# ================= BACKTEST =================

def load_snapshots():
    snaps = []
    for f in ESTIMATES_DIR.glob("*.json"):
        try:
            snaps.append(json.loads(f.read_text()))
        except:
            continue
    return snaps

def build_timelines(snaps):
    timelines = {}
    for snap in snaps:
        listings = snap["data"]["listings"]
        for l in listings.values():
            lid = l["id"]
            if lid not in timelines:
                timelines[lid] = []
            timelines[lid].append(l["_meta"])
    return timelines

def evaluate_formulas(timelines):
    results = {name: {"profits": [], "wins": 0, "total": 0} for name in FORMULAS}

    for lid, history in timelines.items():
        history = sorted(history, key=lambda x: x.get("timestamp", ""))

        first = history[0]
        last = history[-1]

        buy = first.get("price")
        sell = last.get("final_price")

        if not buy or not sell:
            continue

        profit = (sell - buy) / buy

        for name in FORMULAS:
            results[name]["profits"].append(profit)
            results[name]["total"] += 1
            if profit > 0:
                results[name]["wins"] += 1

    return results

def summarize(results):
    summary = {}
    for name, r in results.items():
        if not r["profits"]:
            continue
        avg_profit = sum(r["profits"]) / len(r["profits"])
        win_rate = r["wins"] / r["total"] if r["total"] else 0
        summary[name] = {
            "avg_profit": avg_profit,
            "win_rate": win_rate,
            "samples": r["total"]
        }
    return summary

def save_accuracy(summary):
    ts = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    (ACCURACY_DIR / f"{ts}.json").write_text(json.dumps(summary, indent=2))

# ================= UI =================

def fmt(x): return f"${x:,.2f}"

def display(sorted_list, formula, show_all):
    total = len(sorted_list)
    show_n = total if show_all else min(5, total)

    print("\n" + "-"*100)
    print(f"Leaderboard | {formula} | Showing {show_n}/{total}")
    print("-"*100)

    print(f"{'#':<3} {'ID':<12} {'Price':>10} {'MSRP':>12} {'Final':>10} {'Qty':>5} {'Score':>10}")
    print("-"*100)

    for i in range(show_n):
        l = sorted_list[i]
        fp = final_price(l)

        print(
            f"{i+1:<3} {l['id']:<12} "
            f"{fmt(price(l)):>10} "
            f"{fmt(msrp(l)):>12} "
            f"{fmt(fp) if fp else '-':>10} "
            f"{qty(l):>5} "
            f"{get_score(l, formula):>10.2f}"
        )

    print("-"*100)

    movers = detect_movers(sorted_list)

    if movers:
        print("\nMovers (rank jump >= 5)")
        print("-"*50)
        for m in movers[:5]:
            print(f"{m[0]} moved {m[1]} → {m[2]}")
        print("-"*50)

def countdown(sec):
    try:
        for i in range(sec, 0, -1):
            print(f"\rNext update in {i:>3}s", end="", flush=True)
            time.sleep(1)
        print()
    except KeyboardInterrupt:
        print("\nStopped.")
        raise SystemExit

def dashboard():
    snaps = load_snapshots()
    timelines = build_timelines(snaps)
    results = evaluate_formulas(timelines)
    summary = summarize(results)

    print("\n" + "="*80)
    print("FORMULA PERFORMANCE")
    print("="*80)
    print(f"{'Formula':<20} {'Win%':>8} {'Avg Profit':>12} {'Samples':>10}")
    print("-"*80)

    for name, s in summary.items():
        print(
            f"{name:<20} "
            f"{s['win_rate']*100:>7.1f}% "
            f"{s['avg_profit']*100:>11.2f}% "
            f"{s['samples']:>10}"
        )

    print("="*80)

    save_accuracy(summary)

# ================= RUN =================

def run(formula, show_all, loop):
    global LAST_HASH

    while True:
        toc = load_toc()
        load_json_cached.cache_clear()

        out = build_output(toc)

        current_hash = hashlib.md5(json.dumps(out, sort_keys=True).encode()).hexdigest()

        if current_hash != LAST_HASH:
            save_snapshot(out)
            LAST_HASH = current_hash

        save_latest(out)

        sorted_list = sort_by(out, formula)

        print("\033c", end="")
        display(sorted_list, formula, show_all)

        if not loop:
            break

        countdown(REFRESH_SECONDS)

# ================= CLI =================

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--sort", default="deal_score")
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--loop", action="store_true")
    parser.add_argument("--dash", action="store_true")

    args = parser.parse_args()

    if args.dash:
        dashboard()
    else:
        run(args.sort, args.all, args.loop)

# ================= TODO =================
# [ ] normalized_pricing(l)
#     → include: price, shipping, total_cost, msrp
#     → unify all cost-related fields into one structure
# [ ] normalized_auction(l)
#     → include: bids, start_time, end_time, time_remaining
#     → enable auction timing + velocity logic
# [ ] grouped_items(l)
#     → cluster similar item names
#     → merge duplicates (AirPods vs Airpods vs Apple AirPods)
#     → enable accurate per-product valuation
# [ ] brand normalization
#     → standardize casing (apple → Apple)
#     → map aliases (HP → Hewlett-Packard)
#     → infer missing brand from item name
# [ ] category normalization
#     → standardize categories across listings
#     → map similar categories together
# [ ] item keyword extraction
#     → extract model numbers / key terms from item names
#     → improve API matching (eBay, etc.)
# [ ] external pricing integration
#     → use normalized_items(l)
#     → fetch market price per item
#     → store alongside value
# [ ] profit estimation formula
#     → use normalized_pricing(l)
#     → compare total_cost vs estimated resale
# [ ] buy signal system
#     → combine score + movers + pricing gap
#     → output actionable listings
# [ ] performance optimization
#     → cache normalized_items(l)
#     → avoid repeated processing in formulas
# ========================================