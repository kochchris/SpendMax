"""Teach the card lookup what common merchants code as.

    python -m spendmax.seed_merchants           # preview on an in-memory copy, change nothing
    python -m spendmax.seed_merchants --apply   # back up, then add them for real

Nothing is ever re-filed: new merchants become lookup-only rules, and merchants
you already have a rule for keep it and only gain a category for cards. One
that already has a card category is skipped. These are best guesses: the card's
issuer decides what a store codes as.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys

from spendmax import db, merchants

RESTAURANT, FAST_FOOD, COFFEE = ("FOOD_AND_DRINK_RESTAURANT", "FOOD_AND_DRINK_FAST_FOOD", "FOOD_AND_DRINK_COFFEE")
GAS, GROCERIES = "TRANSPORTATION_GAS", "FOOD_AND_DRINK_GROCERIES"
SUPERSTORE, ONLINE = "GENERAL_MERCHANDISE_SUPERSTORES", "GENERAL_MERCHANDISE_ONLINE_MARKETPLACES"
PHARMACY = "MEDICAL_PHARMACIES_AND_SUPPLEMENTS"
TV, MUSIC, GAMES = "ENTERTAINMENT_TV_AND_MOVIES", "ENTERTAINMENT_MUSIC_AND_AUDIO", "ENTERTAINMENT_VIDEO_GAMES"
EVENTS = "ENTERTAINMENT_SPORTING_EVENTS_AMUSEMENT_PARKS_AND_MUSEUMS"
PHONE, POWER = "RENT_AND_UTILITIES_TELEPHONE", "RENT_AND_UTILITIES_GAS_AND_ELECTRICITY"
SOFTWARE, AUTO_SERVICE = "GENERAL_SERVICES_OTHER_GENERAL_SERVICES", "GENERAL_SERVICES_AUTOMOTIVE"
AUTO_PARTS = "GENERAL_MERCHANDISE_OTHER_GENERAL_MERCHANDISE"

# group -> [(Plaid category, merchants)]
SEEDS = {
    "Gas": [(GAS, "Wawa, Sheetz, Sunoco, Exxon, Mobil, Shell, BP, Speedway, Royal Farms, Costco Gas")],
    "Groceries": [(GROCERIES, "ShopRite, Giant, Acme, Aldi, Lidl, Trader Joe's, Whole Foods, Wegmans, Grocery Outlet")],
    "Wholesale": [(SUPERSTORE, "Costco, BJ's, Sam's Club")],
    "Dining": [(FAST_FOOD, "Chipotle, Chick-fil-A, McDonald's, Wendy's, Taco Bell, Burger King, Popeyes, Five Guys, Panera"),
               (RESTAURANT, "Buffalo Wild Wings, Texas Roadhouse, Olive Garden")],
    "Coffee": [(COFFEE, "Starbucks, Dunkin'")],
    "Pharmacy": [(PHARMACY, "CVS, Walgreens, Rite Aid")],
    "Streaming": [(TV, "Netflix, Hulu, Disney+, Max, YouTube Premium, Peacock, Paramount+"), (MUSIC, "Spotify, Apple Music")],
    "Online shopping": [(ONLINE, "Amazon, eBay, Etsy, Chewy")],
    "Superstores": [(SUPERSTORE, "Walmart, Target")],
    "Home improvement": [("HOME_IMPROVEMENT_HARDWARE", "Home Depot, Lowe's, Harbor Freight")],
    "Auto": [(AUTO_PARTS, "Advance Auto, AutoZone, O'Reilly"), (AUTO_SERVICE, "Pep Boys, Firestone, Jiffy Lube")],
    "Travel and transit": [("TRANSPORTATION_PUBLIC_TRANSIT", "SEPTA"), ("TRAVEL_LODGING", "Airbnb")],
    "Rideshare": [("TRANSPORTATION_TAXIS_AND_RIDE_SHARES", "Uber, Lyft")],
    "Phone and utilities": [(PHONE, "Verizon, T-Mobile, AT&T"), (POWER, "PECO")],
    "Software": [(SOFTWARE, "Apple.com, Google, Microsoft, Adobe, Claude, Anthropic, OpenAI")],
    "Gyms": [("PERSONAL_CARE_GYMS_AND_FITNESS_CENTERS", "Planet Fitness, LA Fitness, Retro Fitness")],
    "Entertainment": [(TV, "AMC, Regal"), (EVENTS, "Ticketmaster"), (GAMES, "Steam, PlayStation, Xbox")],
    "Delivery apps": [(RESTAURANT, "DoorDash, Grubhub, Uber Eats"), (GROCERIES, "Instacart")],
}

_WAREHOUSE = "Warehouse clubs usually don't earn grocery rates."
_SUPERSTORE = "Superstores usually don't earn grocery rates."
_DELIVERY = "Usually codes as dining, sometimes as online shopping."
NOTES = {
    "Wawa": "At the pump. Purchases inside the store may not earn gas rates.",
    "Sheetz": "At the pump. Purchases inside the store may not earn gas rates.",
    "Royal Farms": "At the pump. Purchases inside the store may not earn gas rates.",
    "Costco": _WAREHOUSE, "BJ's": _WAREHOUSE, "Sam's Club": _WAREHOUSE, "Walmart": _SUPERSTORE, "Target": _SUPERSTORE,
    "DoorDash": _DELIVERY, "Grubhub": _DELIVERY, "Uber Eats": _DELIVERY,
    "Instacart": "Uncertain: may code as groceries, dining or online shopping.",
}

ALL = [(group, name, code) for group, parts in SEEDS.items() for code, names in parts for name in names.split(", ")]
_NOTES = {(merchants.clean(name).replace(" ", ""), code): NOTES[name] for _, name, code in ALL if name in NOTES}


_NAMES = {merchants.clean(name): name for _, name, _ in ALL}


def display_name(pattern: str) -> str:
    """CHICK FIL A -> Chick-fil-A. Merchants you added yourself get plain capitals."""
    return _NAMES.get(pattern, pattern.title())


def note_for(pattern: str, code: str | None) -> str | None:
    """The caveat for a seeded merchant, unless you've changed its category."""
    return _NOTES.get((pattern.replace(" ", ""), code))


def seed(conn: sqlite3.Connection) -> dict[str, list[tuple[str, str, str]]]:
    """Add what's missing, all or nothing. Returns (group, merchant, category) lists."""
    out = {"added": [], "kept": [], "skipped": []}
    with db.transaction(conn):
        filed = _filed(conn)
        for group, name, code in ALL:
            existing = merchants.same_merchant(conn, name)
            if any(r["reward_category"] for r in existing):
                out["skipped"].append((group, name, existing[0]["reward_category"] or code))
                continue
            merchants.put(conn, merchants.clean(name), code)
            out["kept" if existing else "added"].append((group, name, code))
        if _filed(conn) != filed:
            raise RuntimeError("seeding would have re-filed transactions")
    return out


def _filed(conn) -> list[tuple]:
    return [tuple(r) for r in conn.execute("SELECT id, category_id, category_manual FROM transactions ORDER BY id")]


def describe(result: dict) -> str:
    titles = {"added": "New, lookup only", "kept": "Already have a rule: filing unchanged, card category added",
              "skipped": "Skipped: already has a card category"}
    lines = []
    for key, title in titles.items():
        lines.append(f"\n{title} ({len(result[key])})")
        groups: dict[tuple[str, str], list[str]] = {}
        for group, name, code in result[key]:
            groups.setdefault((group, code), []).append(name)
        lines += [f"  {group} [{code}]: {', '.join(names)}" for (group, code), names in groups.items()]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> None:
    from spendmax.backup import backup
    from spendmax.config import ConfigError, load_config
    from spendmax.seed_cards import copy_in_memory

    parser = argparse.ArgumentParser(prog="python -m spendmax.seed_merchants",
                                     description="Teach the card lookup what common merchants code as.")
    parser.add_argument("--apply", action="store_true", help="back up, then change the real database")
    args = parser.parse_args(argv)
    try:
        env = load_config().plaid_env
        path = db.db_path_for(env)
        if args.apply:
            seed(rehearsal := copy_in_memory(path))  # fail here, before touching anything
            rehearsal.close()
            print(f"Backed up to {backup(path)}")
        conn = db.open_for(env) if args.apply else copy_in_memory(path)
        try:
            print(describe(seed(conn)))
        finally:
            conn.close()
    except (ConfigError, sqlite3.Error, OSError, RuntimeError) as err:
        sys.exit(f"Nothing added: {err}")
    print("\nNo transactions were re-filed." + ("" if args.apply else " Preview only: nothing was changed. Add --apply to do it for real."))


if __name__ == "__main__":
    main()
