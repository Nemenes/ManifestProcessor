import json
import time
import argparse
from pathlib import Path
from functools import lru_cache

# ================= CONFIG =================

ESTIMATES_DIR = Path("estimates")
BASE_DB = Path("../TechLiquidators Listings/History_All_JSON")

REFRESH_SECONDS = 30

# ================= LOAD LATEST SNAPSHOT =================

def get_latest_snapshot():
    files = sorted(ESTIMATES_DIR.glob("*.json"))
    if not files:
        return None
    return json.loads(files[-1].read_text())

# ================= PATH RESOLUTION =================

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

# ================= HELPERS =================

def get(d, *keys, default=0):
    for k in keys:
        if not isinstance(d, dict):
            return default
        d = d.get(k)
    return d if d is not None else default

def price(l): return get(detail(l), "auction", "current_price_cents") / 100
def msrp(l): return get(detail(l), "extended_msrp_cents") / 100
def qty(l): return get(detail(l), "total_quantity") or 1
def watchers(l): return get(detail(l), "total_watchers")
def bids(l): return len(get(detail(l), "auction", "bids", default=[]))

def final_price(l):
    d = detail(l)
    if d.get("status") == "sold":
        return get(d, "auction", "winning_bid_amount_cents") / 100
    return None

def is_live(l):
    return detail(l).get("status") != "sold"

def is_sold(l):
    return detail(l).get("status") == "sold"

def fmt(x):
    return f"${x:,.2f}"

# ================= BUILD TABLE =================

def build_rows(snapshot, mode):
    rows = []
    listings = snapshot["data"]["listings"]

    for l in listings.values():

        # FILTER MODES
        if mode == "live" and not is_live(l):
            continue
        if mode == "sold" and not is_sold(l):
            continue

        row = {
            "id": l["id"],
            "price": price(l),
            "msrp": msrp(l),
            "qty": qty(l),
            "watchers": watchers(l),
            "bids": bids(l),
            "final": final_price(l),
        }

        for f in l.get("Formulas", []):
            row[f["name"]] = f["score"]

        rows.append(row)

    return rows

# ================= SORT =================

def sort_rows(rows, key):
    return sorted(rows, key=lambda r: r.get(key, 0) or 0, reverse=True)

# ================= UI =================

def display(rows, sort_key, mode, show_n=10):
    print("\033c", end="")

    print("="*120)
    print(f"Leaderboard | Mode: {mode.upper()} | Sort: {sort_key} | Showing {min(show_n,len(rows))}/{len(rows)}")
    print("="*120)

    print(f"{'#':<3} {'ID':<12} {'Price':>10} {'MSRP':>12} {'Final':>10} {'Qty':>5} {'Bids':>5} {'Watch':>6} {'Score':>10}")
    print("-"*120)

    for i, r in enumerate(rows[:show_n]):
        print(
            f"{i+1:<3} "
            f"{r['id']:<12} "
            f"{fmt(r['price']):>10} "
            f"{fmt(r['msrp']):>12} "
            f"{fmt(r['final']) if r['final'] else '-':>10} "
            f"{r['qty']:>5} "
            f"{r['bids']:>5} "
            f"{r['watchers']:>6} "
            f"{round(r.get(sort_key,0),2):>10}"
        )

    print("-"*120)

    print("\nSort:")
    print("  d=deal | s=sniper | p=price | m=msrp | q=qty | w=watchers | b=bids")

    print("\nMode:")
    print("  l=live | s=sold | a=all")

    print("\nOther:")
    print("  r=refresh | x=exit")

# ================= INTERACTIVE LOOP =================

def run():
    sort_key = "deal_score"
    mode = "live"

    while True:
        snap = get_latest_snapshot()
        if not snap:
            print("No snapshots found.")
            return

        rows = build_rows(snap, mode)
        rows = sort_rows(rows, sort_key)

        display(rows, sort_key, mode)

        cmd = input(">> ").strip().lower()

        if cmd == "x":
            break

        # SORT
        elif cmd == "d":
            sort_key = "deal_score"
        elif cmd == "s":
            sort_key = "sniper_score"
        elif cmd == "p":
            sort_key = "price"
        elif cmd == "m":
            sort_key = "msrp"
        elif cmd == "q":
            sort_key = "qty"
        elif cmd == "w":
            sort_key = "watchers"
        elif cmd == "b":
            sort_key = "bids"

        # MODE
        elif cmd == "l":
            mode = "live"
        elif cmd == "s":
            mode = "sold"
        elif cmd == "a":
            mode = "all"

        elif cmd == "r":
            continue

# ================= MAIN =================

if __name__ == "__main__":
    run()