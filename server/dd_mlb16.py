"""MLB 16: The Show (BCUS01089) Diamond Dynasty extensions.

Handles all new and changed MLB 16 DD routes cleanly outside the shared MLB 15
dd.py core:
  - Show Shop (show_shop_product.*)
  - Card Collection & Quick Sell (inventory.view_collection, inventory.quick_sell, item.view_player)
  - Unified game create/view/details & history (mlb_game.*, player_archive.history, player.deserter*)
  - Captains & Ticket Counter (faction.view, faction.view_store, faction.purchase_product)
  - Missions (mlb_quest.view, mlb_quest.advance, mlb_quest.complete)
  - Conquest hex map (arena_quests.*)
  - Battle Royale / Gauntlet (arena_gauntlet.*, arena_squad.view_picks/pick_card/view_rewards/delete_gauntlet)
  - Additional MLB 16 DD/profile/announcement routes
"""

import datetime
import json
import random

from xml_proto import bounded_int, elem

# ---------------------------------------------------------------------------
# Quick-sell values per MLB 16 rarity (0..4)
# ---------------------------------------------------------------------------
QUICK_SELL_VALUES = {
    0: 5,     # Common
    1: 25,    # Bronze
    2: 100,   # Silver
    3: 1000,  # Gold
    4: 5000,  # Diamond
}

# ---------------------------------------------------------------------------
# Show Shop (replaces dlc_item.*)
# ---------------------------------------------------------------------------
SHOW_SHOP_PRODUCTS = (
    {
        "id": 10081,
        "product_id": 10081,
        "pack_id": 10081,
        "pack_type": "standard",
        "name": "Standard Pack",
        "description": "6 player cards and 2 items (equipment, stadiums, or sponsorships).",
        "product_enum": 400,
        "product_enum_value": 10081,
        "psn_product_id": "PACKSTD",
        "display_value": "1 Pack",
        "display_cost": "1,000",
        "cost": 1000,
        "uses": 0,
        "texture_name": "16_standardpack",
        "count": 1,
    },
    {
        "id": 10142,
        "product_id": 10142,
        "pack_id": 10142,
        "pack_type": "position",
        "name": "Position Players Pack",
        "description": "6 position players with boosted odds for Silver and Gold hitters.",
        "product_enum": 400,
        "product_enum_value": 10142,
        "psn_product_id": "PACKPOS",
        "display_value": "1 Pack",
        "display_cost": "1,500",
        "cost": 1500,
        "uses": 0,
        "texture_name": "16_positionpack",
        "count": 1,
    },
    {
        "id": 10143,
        "product_id": 10143,
        "pack_id": 10143,
        "pack_type": "pitcher",
        "name": "Pitchers Pack",
        "description": "6 pitchers with boosted odds for Silver and Gold arms.",
        "product_enum": 400,
        "product_enum_value": 10143,
        "psn_product_id": "PACKPIT",
        "display_value": "1 Pack",
        "display_cost": "1,500",
        "cost": 1500,
        "uses": 0,
        "texture_name": "16_pitcherspack",
        "count": 1,
    },
    {
        "id": 10084,
        "product_id": 10084,
        "pack_id": 10081,
        "pack_type": "standard",
        "name": "10-Pack Bundle",
        "description": "10 Standard Packs plus a guaranteed Silver or better player topper.",
        "product_enum": 400,
        "product_enum_value": 10084,
        "psn_product_id": "PACK10",
        "display_value": "10 Packs",
        "display_cost": "10,000",
        "cost": 10000,
        "uses": 0,
        "texture_name": "16_box_10packs",
        "count": 10,
    },
    {
        "id": 10085,
        "product_id": 10085,
        "pack_id": 10081,
        "pack_type": "standard",
        "name": "20-Pack Bundle",
        "description": "20 Standard Packs for building your Diamond Dynasty squad.",
        "product_enum": 400,
        "product_enum_value": 10085,
        "psn_product_id": "PACK20",
        "display_value": "20 Packs",
        "display_cost": "20,000",
        "cost": 20000,
        "uses": 0,
        "texture_name": "16_box_20packs",
        "count": 20,
    },
    {
        "id": 10086,
        "product_id": 10086,
        "pack_id": 10086,
        "pack_type": "legend",
        "name": "Bases Loaded Pack",
        "description": "Premium pack featuring boosted odds for Diamond and Legend Series cards.",
        "product_enum": 400,
        "product_enum_value": 10086,
        "psn_product_id": "PACKLEG",
        "display_value": "1 Pack",
        "display_cost": "5,000",
        "cost": 5000,
        "uses": 0,
        "texture_name": "16_standardpack",
        "count": 1,
    },
)

SHOW_SHOP_FRAN_PRODUCTS = (
    {
        "id": 10016,
        "name": "Franchise Budget Increase",
        "cost": 1000,
        "display_cost": "1,000",
        "display_value": "4 Mil",
        "psn_product_id": "FRAN20",
        "texture_name": "gmlogo_franchise",
        "description": "Franchise Budget is used to pay your players contracts. Bonus Budget means more to spend on free agents, contract extentions, contract renewals, and financial leeway to make blockbuster trades.",
        "product_enum": 200,
        "product_enum_value": 4000000,
        "uses": 0,
    },
    {
        "id": 10017,
        "name": "Franchise Budget Increase",
        "cost": 5500,
        "display_cost": "5,500",
        "display_value": "22 Mil",
        "psn_product_id": "FRA120",
        "texture_name": "gmlogo_franchise",
        "description": "Franchise Budget is used to pay your players contracts. Bonus Budget means more to spend on free agents, contract extentions, contract renewals, and financial leeway to make blockbuster trades.",
        "product_enum": 200,
        "product_enum_value": 22000000,
        "uses": 0,
    },
    {
        "id": 10018,
        "name": "Franchise Budget Increase",
        "cost": 12000,
        "display_cost": "12,000",
        "display_value": "48 Mil",
        "psn_product_id": "FRA250",
        "texture_name": "gmlogo_franchise",
        "description": "Franchise Budget is used to pay your players contracts. Bonus Budget means more to spend on free agents, contract extentions, contract renewals, and financial leeway to make blockbuster trades.",
        "product_enum": 200,
        "product_enum_value": 48000000,
        "uses": 0,
    },
)

SHOW_SHOP_RTTS_PRODUCTS = (
    {
        "id": 10002,
        "name": "Road to the Show Training Points",
        "cost": 1000,
        "display_cost": "1,000",
        "display_value": "1,000",
        "psn_product_id": "RTTS1K",
        "texture_name": "gmlogo_roadshow",
        "description": "Road to the Show Training Points are used to increase your player's attributes. Visit the Training screen to allocate your points and execute the training of your choice.",
        "product_enum": 100,
        "product_enum_value": 1000,
        "uses": 0,
    },
    {
        "id": 10004,
        "name": "Road to the Show Training Points",
        "cost": 5500,
        "display_cost": "5,500",
        "display_value": "5,500",
        "psn_product_id": "RTTS6K",
        "texture_name": "gmlogo_roadshow",
        "description": "Road to the Show Training Points are used to increase your player's attributes. Visit the Training screen to allocate your points and execute the training of your choice.",
        "product_enum": 100,
        "product_enum_value": 5500,
        "uses": 0,
    },
    {
        "id": 10005,
        "name": "Road to the Show Training Points",
        "cost": 12000,
        "display_cost": "12,000",
        "display_value": "12,000",
        "psn_product_id": "RTTS12K",
        "texture_name": "gmlogo_roadshow",
        "description": "Road to the Show Training Points are used to increase your player's attributes. Visit the Training screen to allocate your points and execute the training of your choice.",
        "product_enum": 100,
        "product_enum_value": 12000,
        "uses": 0,
    },
    {
        "id": 10019,
        "name": "Road to the Show Heal Injury",
        "cost": 1000,
        "display_cost": "1,000",
        "display_value": "1",
        "psn_product_id": "HEAL01",
        "texture_name": "gmlogo_roadshow",
        "description": "Road to the Show Heal Injury uses advanced medicine from the future to get your player right back in the action. NOTE: Usage of advanced medicine from the future has not yet been outlined in the MLB rulebook.",
        "product_enum": 101,
        "product_enum_value": 0,
        "uses": 0,
    },
    {
        "id": 10020,
        "name": "RTTS 2x Boost for Position Player",
        "cost": 1000,
        "display_cost": "1,000",
        "display_value": "20 Games",
        "psn_product_id": "TRPS2X",
        "texture_name": "gmlogo_roadshow",
        "description": "RTTS 2x Boost will double your performance based training point earnings for a duration.",
        "product_enum": 102,
        "product_enum_value": 20,
        "uses": 0,
    },
    {
        "id": 10021,
        "name": "RTTS 2x Boost for Position Player",
        "cost": 5500,
        "display_cost": "5,500",
        "display_value": "120 games",
        "psn_product_id": "TRPS4X",
        "texture_name": "gmlogo_roadshow",
        "description": "RTTS 2x Boost will double your performance based training point earnings for a duration.",
        "product_enum": 102,
        "product_enum_value": 120,
        "uses": 0,
    },
    {
        "id": 10022,
        "name": "RTTS 2x Boost for Pitcher",
        "cost": 1000,
        "display_cost": "1,000",
        "display_value": "25 innings",
        "psn_product_id": "TRPT2X",
        "texture_name": "gmlogo_roadshow",
        "description": "RTTS 2x Boost will double your performance based training point earnings for a duration.",
        "product_enum": 103,
        "product_enum_value": 25,
        "uses": 0,
    },
    {
        "id": 10023,
        "name": "RTTS 2x Boost for Pitcher",
        "cost": 5500,
        "display_cost": "5,500",
        "display_value": "150 innings",
        "psn_product_id": "TRPT4X",
        "texture_name": "gmlogo_roadshow",
        "description": "RTTS 2x Boost will double your performance based training point earnings for a duration.",
        "product_enum": 103,
        "product_enum_value": 150,
        "uses": 0,
    },
)

SHOW_SHOP_ALL_BY_ID = {
    int(p["id"]): p
    for p in (*SHOW_SHOP_PRODUCTS, *SHOW_SHOP_FRAN_PRODUCTS, *SHOW_SHOP_RTTS_PRODUCTS)
}


def _product_xml(p):
    return elem("product", {
        "id": int(p["id"]),
        "name": p["name"],
        "cost": int(p["cost"]),
        "display_cost": p["display_cost"],
        "display_value": p["display_value"],
        "psn_product_id": p["psn_product_id"],
        "texture_name": p["texture_name"],
        "description": p["description"],
        "product_enum": int(p["product_enum"]),
        "product_enum_value": int(p["product_enum_value"]),
        "uses": int(p.get("uses", 0)),
    })

# ---------------------------------------------------------------------------
# Captains / Factions (MLB 16 Ticket Counter)
# ---------------------------------------------------------------------------
MLB16_CAPTAINS = (
    {"faction_id": 1, "name": "Josh Donaldson", "team_id": 4, "description": "Earn bonus XP with Clutch (75+) players."},
    {"faction_id": 2, "name": "Jacob deGrom", "team_id": 18, "description": "Earn bonus XP with MLB players 26 or younger."},
    {"faction_id": 3, "name": "Jose Altuve", "team_id": 14, "description": "Earn bonus XP with players 5'10\" or shorter."},
    {"faction_id": 4, "name": "Anthony Rizzo", "team_id": 20, "description": "Earn bonus XP with NL Central players."},
    {"faction_id": 5, "name": "Eric Hosmer", "team_id": 8, "description": "Earn bonus XP with players from the AL Central or West."},
    {"faction_id": 6, "name": "David Ortiz", "team_id": 1, "description": "Earn bonus XP with Power hitters and AL East players."},
)

_MLB_TEAM_SHORT = (
    "BAL", "BOS", "NYY", "TB", "TOR", "CWS", "CLE", "DET", "KC", "MIN",
    "LAA", "OAK", "SEA", "TEX", "HOU", "ATL", "MIA", "WSH", "NYM", "PHI",
    "CHC", "CIN", "MIL", "PIT", "STL", "ARI", "COL", "LAD", "SD", "SF",
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _now_iso():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _truthy(val):
    if isinstance(val, bool):
        return val
    return str(val or "").strip().lower() in ("1", "true", "yes", "on")


def _bool_str(val):
    return "true" if val else "false"


def _next_id(profile):
    nid = int(profile.data.get("next_item_id", 5000))
    profile.data["next_item_id"] = nid + 1
    return nid


def _add_stubs(profile, amount):
    wallet = profile.data.setdefault("wallet", {})
    wallet["stubs"] = int(wallet.get("stubs", profile.stubs)) + int(amount)


def _add_tickets(profile, amount):
    wallet = profile.data.setdefault("wallet", {})
    wallet["tickets"] = int(wallet.get("tickets", profile.tickets)) + int(amount)


def _add_pack_to_profile(profile, pack_def, qty=1):
    packs = profile.data.setdefault("packs", [])
    pid = int(pack_def["pack_id"])
    inc = max(1, int(qty))
    existing = next((p for p in packs if int(p.get("id", 0)) == pid), None)
    if existing is not None:
        existing["quantity"] = int(existing.get("quantity", 0)) + inc
    else:
        packs.append({
            "id": pid,
            "pack_id": pid,
            "item_id": pid,
            "type_id": 4,
            "name": pack_def["name"],
            "description": pack_def["description"],
            "texture_name": pack_def["texture_name"],
            "pack_type": pack_def["pack_type"],
            "type": 1,
            "cost": int(pack_def["cost"]),
            "price": int(pack_def["cost"]),
            "quantity": inc,
        })


def _quick_sell_value(card_or_item):
    rarity = min(4, max(0, int(card_or_item.get("rarity_id", 0) or 0)))
    return QUICK_SELL_VALUES.get(rarity, 25)


def _grant_player_card(profile, card_src):
    if not card_src:
        return None
    inv = profile.data.setdefault("inventory", {})
    cid = int(card_src.get("id", card_src.get("roster_player_id", _next_id(profile))))
    if str(cid) in inv:
        entry = inv[str(cid)]
        entry["quantity"] = int(entry.get("quantity", 1)) + 1
        return entry
    entry = dict(card_src)
    entry["id"] = cid
    entry["item_id"] = cid
    entry["roster_player_id"] = int(card_src.get("roster_player_id", cid))
    entry["type_id"] = 0
    entry["quantity"] = 1
    entry["rarity_id"] = min(4, max(0, int(entry.get("rarity_id", 0))))
    entry["series_id"] = int(entry.get("series_id", 10003 if entry.get("i_am_legend") else 1337))
    inv[str(cid)] = entry
    return entry


def _award_captain_xp(profile, xp_gain=250, ticket_gain=25):
    fstate = _ensure_factions_state(profile)
    active_id = int(fstate.get("active_faction_id", 1))
    cap = fstate["captains"].get(str(active_id))
    if cap is not None:
        cap["xp"] = int(cap.get("xp", 0)) + int(xp_gain)
        while cap["xp"] >= 1000 and cap["level"] < 50:
            cap["xp"] -= 1000
            cap["level"] = int(cap.get("level", 0)) + 1
        cap["level_prog"] = int(cap["xp"] * 100 // 1000)
    _add_tickets(profile, ticket_gain)


# ---------------------------------------------------------------------------
# Factions / Captains persistent state
# ---------------------------------------------------------------------------
def _ensure_factions_state(profile):
    st = profile.data.get("factions")
    if not isinstance(st, dict) or not isinstance(st.get("captains"), dict):
        st = {
            "active_faction_id": 1,
            "captains": {
                str(c["faction_id"]): {"faction_id": c["faction_id"], "level": 1, "xp": 0, "level_prog": 0}
                for c in MLB16_CAPTAINS
            },
        }
        profile.data["factions"] = st
    else:
        for c in MLB16_CAPTAINS:
            st["captains"].setdefault(
                str(c["faction_id"]),
                {"faction_id": c["faction_id"], "level": 1, "xp": 0, "level_prog": 0},
            )
    return st


def _build_captain_store_products(faction_id, roster_players=None):
    exp = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
    pool = [p for p in (roster_players or []) if int(p.get("ovr", 0)) >= 80]
    pool.sort(key=lambda p: (-int(p.get("ovr", 0)), int(p.get("roster_player_id", 0))))
    fid = max(1, min(6, int(faction_id or 1)))
    products = []

    if pool:
        diamonds = [p for p in pool if int(p.get("ovr", 0)) >= 93] or pool[:10]
        golds = [p for p in pool if 85 <= int(p.get("ovr", 0)) < 93] or pool[:20]
        silvers = [p for p in pool if 78 <= int(p.get("ovr", 0)) < 85] or pool[:30]
        picks = [
            (silvers[(fid * 3) % len(silvers)], 250, 0),
            (golds[(fid * 2) % len(golds)], 750, 10),
            (diamonds[(fid - 1) % len(diamonds)], 2300, 30),
        ]
        for idx, (card, cost, req_lvl) in enumerate(picks, start=1):
            products.append({
                "id": fid * 100 + idx,
                "faction_product_id": fid * 100 + idx,
                "product_id": int(card.get("roster_player_id", card.get("id", 0))),
                "faction_id": fid,
                "type_id": 0,
                "item_id": int(card.get("roster_player_id", card.get("id", 0))),
                "name": card.get("name", f"{card.get('first_name', '')} {card.get('last_name', '')}").strip(),
                "description": f"{card.get('display_position', card.get('position', ''))} ({card.get('ovr', 80)} OVR) - Captain Level {req_lvl}",
                "cost": cost,
                "product_display_cost": f"{cost} Tickets",
                "product_currency_type_id": 1,  # Tickets
                "required_level": req_lvl,
                "rarity_id": min(4, max(0, int(card.get("rarity_id", 2)))),
                "product_expires_at": exp,
                "card": card,
            })

    # Always include a Standard Pack option redeemable with Tickets
    products.append({
        "id": fid * 100 + 99,
        "faction_product_id": fid * 100 + 99,
        "product_id": 10081,
        "faction_id": fid,
        "type_id": 4,
        "item_id": 10081,
        "name": "Standard Pack",
        "description": "Redeem Tickets for a Standard Pack (6 players + 2 items).",
        "cost": 50,
        "product_display_cost": "50 Tickets",
        "product_currency_type_id": 1,
        "required_level": 0,
        "rarity_id": 2,
        "product_expires_at": exp,
        "card": None,
    })
    return products


def _faction_view_xml(profile, params=None):
    st = _ensure_factions_state(profile)
    req_fid = bounded_int((params or {}).get("faction_id", 0), 0)
    old_fid = int(st.get("active_faction_id", 1))
    if 1 <= req_fid <= len(MLB16_CAPTAINS) and req_fid != old_fid:
        st["active_faction_id"] = req_fid
        profile.save()
    active_fid = int(st.get("active_faction_id", 1))
    rows = []
    for c in MLB16_CAPTAINS:
        fid = c["faction_id"]
        cstate = st["captains"][str(fid)]
        rows.append(elem("faction", {
            "id": fid,
            "faction_id": fid,
            "name": c["name"],
            "description": c["description"],
            "team_id": c["team_id"],
            "level": int(cstate["level"]),
            "xp": int(cstate["xp"]),
            "level_prog": int(cstate["level_prog"]),
            "is_current": _bool_str(fid == active_fid),
            "tickets": int(profile.tickets),
        }))
    return elem("factions", {
        "count": len(rows),
        "active_faction_id": active_fid,
        "old_faction": old_fid,
        "new_faction": active_fid,
        "tickets": int(profile.tickets),
    }, "".join(rows))


def _faction_store_xml(profile, params=None, roster_players=None):
    st = _ensure_factions_state(profile)
    fid = bounded_int((params or {}).get("faction_id", st.get("active_faction_id", 1)), st.get("active_faction_id", 1))
    fid = max(1, min(len(MLB16_CAPTAINS), fid))
    cmeta = MLB16_CAPTAINS[fid - 1]
    cstate = st["captains"][str(fid)]
    products = _build_captain_store_products(fid, roster_players)
    prod_parts = []
    for p in products:
        attrs = {
            "id": p["id"],
            "faction_product_id": p["faction_product_id"],
            "product_id": p["product_id"],
            "faction_id": p["faction_id"],
            "item_id": p["item_id"],
            "type_id": p["type_id"],
            "name": p["name"],
            "description": p["description"],
            "cost": p["cost"],
            "product_display_cost": p["product_display_cost"],
            "product_currency_type_id": p["product_currency_type_id"],
            "required_level": p["required_level"],
            "rarity_id": p["rarity_id"],
            "product_expires_at": p["product_expires_at"],
        }
        card = p.get("card")
        if card is not None:
            handle = str(card.get("actionshot_handle", ""))
            rpid = int(card.get("roster_player_id", card.get("id", 0)))
            attrs["actionshot_handle"] = handle
            attrs["actionshot_id"] = int(card.get("actionshot_id", rpid))
            if handle:
                attrs["has_actionshot"] = "true"
        prod_parts.append(elem("product", attrs))
    prod_xml = "".join(prod_parts)
    fac_el = elem("faction", {
        "id": fid,
        "faction_id": fid,
        "name": cmeta["name"],
        "level": int(cstate["level"]),
        "xp": int(cstate["xp"]),
        "level_prog": int(cstate["level_prog"]),
        "tickets": int(profile.tickets),
    })
    return fac_el + elem("products", {"count": len(products)}, prod_xml)


def _faction_purchase_xml(profile, params=None, roster_players=None):
    st = _ensure_factions_state(profile)
    fid = bounded_int((params or {}).get("faction_id", st.get("active_faction_id", 1)), st.get("active_faction_id", 1))
    fid = max(1, min(len(MLB16_CAPTAINS), fid))
    fp_id = bounded_int((params or {}).get("faction_product_id", (params or {}).get("product_id", 0)), 0)
    products = _build_captain_store_products(fid, roster_players)
    prod = next((p for p in products if p["faction_product_id"] == fp_id or p["product_id"] == fp_id), products[-1])
    cost = int(prod["cost"])
    if int(profile.tickets) < cost:
        return elem("purchase", {
            "status": "insufficient_tickets",
            "success": "false",
            "tickets": int(profile.tickets),
            "cost": cost,
        })
    _add_tickets(profile, -cost)
    if prod["type_id"] == 4:
        _add_pack_to_profile(profile, SHOW_SHOP_PRODUCTS[0], qty=1)
    elif prod["card"] is not None:
        _grant_player_card(profile, prod["card"])
    profile.save()
    return elem("purchase", {
        "status": "ok",
        "success": "true",
        "faction_product_id": prod["faction_product_id"],
        "product_id": prod["product_id"],
        "name": prod["name"],
        "cost": cost,
        "tickets": int(profile.tickets),
        "stubs": int(profile.stubs),
    })


# ---------------------------------------------------------------------------
# Missions (mlb_quest.*)
# ---------------------------------------------------------------------------
_MISSION_DEFS = (
    {"id": 1001, "group": "Starter", "name": "Create Your Dynasty", "description": "Create your Diamond Dynasty team.", "target": 1, "reward_stubs": 500, "reward_tickets": 25, "reward_xp": 500},
    {"id": 1002, "group": "Starter", "name": "First Victory", "description": "Win 1 Diamond Dynasty game.", "target": 1, "reward_stubs": 750, "reward_tickets": 40, "reward_xp": 750},
    {"id": 1003, "group": "Starter", "name": "Pack Collector", "description": "Open 1 item pack in Diamond Dynasty.", "target": 1, "reward_stubs": 250, "reward_tickets": 20, "reward_xp": 300},
    {"id": 2001, "group": "Statistical", "name": "Five-Win Streak", "description": "Win 5 Diamond Dynasty games.", "target": 5, "reward_stubs": 2500, "reward_tickets": 100, "reward_xp": 1500},
    {"id": 2002, "group": "Statistical", "name": "Dynasty Veteran", "description": "Play 10 Diamond Dynasty games.", "target": 10, "reward_stubs": 3000, "reward_tickets": 150, "reward_xp": 2000},
    {"id": 3001, "group": "Collections", "name": "Clubhouse Builder", "description": "Own at least 35 player cards.", "target": 35, "reward_stubs": 1000, "reward_tickets": 50, "reward_xp": 1000},
    {"id": 3002, "group": "Collections", "name": "50-Card Collection", "description": "Own at least 50 player cards.", "target": 50, "reward_stubs": 2000, "reward_tickets": 100, "reward_xp": 1500},
    {"id": 4001, "group": "Conquest", "name": "First Territory", "description": "Control 5 Conquest territories.", "target": 5, "reward_stubs": 500, "reward_tickets": 40, "reward_xp": 500},
    {"id": 4002, "group": "Conquest", "name": "Stronghold Conqueror", "description": "Capture 3 MLB Conquest strongholds.", "target": 3, "reward_stubs": 2500, "reward_tickets": 125, "reward_xp": 2000},
)


def _mission_progress(profile, mdef):
    mid = mdef["id"]
    games = profile.data.get("games", []) or []
    wins = int(profile.data.get("wins", 0))
    inv_count = len(profile.data.get("inventory", {}) or {})
    if mid == 1001:
        return 1 if profile.has_team() else 0
    if mid == 1002:
        return wins
    if mid == 1003:
        return int(profile.data.get("packs_opened", 0))
    if mid == 2001:
        return wins
    if mid == 2002:
        return len(games)
    if mid in (3001, 3002):
        return inv_count
    if mid == 4001:
        cq = _ensure_conquest_state(profile)
        return sum(1 for t in cq["territories"] if t["owner_id"] == 0)
    if mid == 4002:
        cq = _ensure_conquest_state(profile)
        return sum(1 for t in cq["territories"] if t["is_stronghold"] and t["original_owner"] != 0 and t["owner_id"] == 0)
    return 0


def _ensure_missions_state(profile):
    st = profile.data.get("missions")
    if not isinstance(st, dict):
        st = {}
        profile.data["missions"] = st
    for m in _MISSION_DEFS:
        st.setdefault(str(m["id"]), {"state_id": 0, "claimed": False})
    return st


def _missions_view_xml(profile, params=None):
    st = _ensure_missions_state(profile)
    group_filter = str((params or {}).get("filter_quest_group", "") or "").strip().lower()
    rows = []
    for m in _MISSION_DEFS:
        if group_filter and group_filter not in ("all", "0") and m["group"].lower() != group_filter:
            continue
        ms = st[str(m["id"])]
        prog = min(m["target"], _mission_progress(profile, m))
        ready = (not ms.get("claimed")) and prog >= m["target"]
        state_id = 2 if ms.get("claimed") else (1 if ready else 0)
        ms["state_id"] = state_id
        reward_el = elem("reward", {
            "stubs": m["reward_stubs"],
            "tickets": m["reward_tickets"],
            "xp": m["reward_xp"],
        })
        rows.append(elem("quest", {
            "id": m["id"],
            "mlb_quest_id": m["id"],
            "group": m["group"],
            "name": m["name"],
            "description": m["description"],
            "progress": prog,
            "target": m["target"],
            "state_id": state_id,
            "is_ready_index": 1 if ready else 0,
            "is_complete": _bool_str(bool(ms.get("claimed"))),
            "json_data": json.dumps({"progress": prog, "target": m["target"]}),
        }, reward_el))
    return elem("quests", {"count": len(rows)}, "".join(rows))


def _mission_advance_xml(profile, params=None):
    st = _ensure_missions_state(profile)
    qid = bounded_int((params or {}).get("mlb_quest_id", (params or {}).get("id", 0)), 0)
    mdef = next((m for m in _MISSION_DEFS if m["id"] == qid), None)
    if mdef is None:
        return elem("advancement_results", {"status": "not_found", "mlb_quest_id": qid})
    ms = st[str(qid)]
    prog = min(mdef["target"], _mission_progress(profile, mdef))
    if ms.get("claimed"):
        return elem("advancement_results", {"status": "already_claimed", "mlb_quest_id": qid, "state_id": 2})
    if prog < mdef["target"]:
        return elem("advancement_results", {"status": "incomplete", "mlb_quest_id": qid, "state_id": 0, "progress": prog, "target": mdef["target"]})
    ms["claimed"] = True
    ms["state_id"] = 2
    _add_stubs(profile, mdef["reward_stubs"])
    _award_captain_xp(profile, xp_gain=mdef["reward_xp"], ticket_gain=mdef["reward_tickets"])
    profile.save()
    return elem("advancement_results", {
        "status": "ok",
        "mlb_quest_id": qid,
        "state_id": 2,
        "stubs_earned": mdef["reward_stubs"],
        "tickets_earned": mdef["reward_tickets"],
        "xp_earned": mdef["reward_xp"],
        "stubs": int(profile.stubs),
        "tickets": int(profile.tickets),
    }, elem("reward", {
        "stubs": mdef["reward_stubs"],
        "tickets": mdef["reward_tickets"],
        "xp": mdef["reward_xp"],
    }))


# ---------------------------------------------------------------------------
# Conquest (arena_quests.*)
# ---------------------------------------------------------------------------
_CONQUEST_PHASES = ("attack", "steal", "reinforce", "move")


def _default_conquest_state():
    territories = [
        {"id": 1, "hex_id": 1, "name": "Your Stronghold", "owner_id": 0, "original_owner": 0, "fans": 12, "is_stronghold": True, "neighbors": [2, 3, 4]},
        {"id": 2, "hex_id": 2, "name": "Plains Hex", "owner_id": 0, "original_owner": 0, "fans": 4, "is_stronghold": False, "neighbors": [1, 5]},
        {"id": 3, "hex_id": 3, "name": "Neutral Frontier", "owner_id": -1, "original_owner": -1, "fans": 0, "is_stronghold": False, "neighbors": [1, 4, 6]},
        {"id": 4, "hex_id": 4, "name": "West Corridor", "owner_id": -1, "original_owner": -1, "fans": 0, "is_stronghold": False, "neighbors": [1, 3, 7]},
    ]
    # Include 30 MLB team strongholds with simple adjacency rings
    for tid in range(30):
        terr_id = 5 + tid
        neighbors = [max(1, terr_id - 1)]
        if terr_id < 34:
            neighbors.append(terr_id + 1)
        if tid < 3:
            neighbors.append(2 + tid)
        territories.append({
            "id": terr_id,
            "hex_id": terr_id,
            "name": f"{_MLB_TEAM_SHORT[tid]} Stronghold",
            "owner_id": tid + 1,
            "original_owner": tid + 1,
            "fans": 6 + (tid % 5) * 2,
            "is_stronghold": True,
            "team_id": tid,
            "neighbors": neighbors,
        })
    return {
        "turn": 1,
        "phase": "attack",
        "reinforcements": 5,
        "territories": territories,
    }


def _ensure_conquest_state(profile):
    cq = profile.data.get("conquest")
    if not isinstance(cq, dict) or not isinstance(cq.get("territories"), list) or not cq["territories"]:
        cq = _default_conquest_state()
        profile.data["conquest"] = cq
    return cq


def _conquest_find_terr(cq, terr_id):
    return next((t for t in cq["territories"] if int(t["id"]) == int(terr_id)), None)


def _conquest_view_xml(profile, extra=None):
    cq = _ensure_conquest_state(profile)
    rows = "".join(
        elem("territory", {
            "id": t["id"],
            "hex_id": t["hex_id"],
            "name": t["name"],
            "owner_id": t["owner_id"],
            "fans": t["fans"],
            "is_stronghold": _bool_str(t["is_stronghold"]),
            "team_id": t.get("team_id", -1),
        })
        for t in cq["territories"]
    )
    attrs = {
        "turn": int(cq.get("turn", 1)),
        "phase": cq.get("phase", "attack"),
        "reinforcements": int(cq.get("reinforcements", 0)),
        "owned_count": sum(1 for t in cq["territories"] if t["owner_id"] == 0),
        "strongholds_owned": sum(1 for t in cq["territories"] if t["is_stronghold"] and t["owner_id"] == 0),
    }
    if extra:
        attrs.update(extra)
    return elem("quests", {"count": 1}, elem("quest", attrs, rows))


def _handle_conquest_route(route, profile, params):
    cq = _ensure_conquest_state(profile)
    if route == "arena_quests.view":
        return _conquest_view_xml(profile)

    if route == "arena_quests.restart":
        profile.data["conquest"] = _default_conquest_state()
        profile.save()
        return _conquest_view_xml(profile, {"status": "restarted"})

    if route == "arena_quests.skip_phase":
        cur = cq.get("phase", "attack")
        idx = _CONQUEST_PHASES.index(cur) if cur in _CONQUEST_PHASES else 0
        nxt = _CONQUEST_PHASES[(idx + 1) % len(_CONQUEST_PHASES)]
        cq["phase"] = nxt
        if nxt == "attack":
            cq["turn"] = int(cq.get("turn", 1)) + 1
            owned = sum(1 for t in cq["territories"] if t["owner_id"] == 0)
            cq["reinforcements"] = max(3, owned // 3 + 1)
        profile.save()
        return _conquest_view_xml(profile)

    if route == "arena_quests.attack_empty":
        src_id = bounded_int(params.get("terr_id_from", params.get("hex_id_from", 1)), 1)
        dst_id = bounded_int(params.get("terr_id_to", params.get("hex_id_to", 3)), 3)
        src = _conquest_find_terr(cq, src_id)
        dst = _conquest_find_terr(cq, dst_id)
        if src and dst and src["owner_id"] == 0 and dst["owner_id"] == -1 and src["fans"] > 1:
            move_fans = max(1, src["fans"] - 1)
            src["fans"] -= move_fans
            dst["owner_id"] = 0
            dst["fans"] = move_fans
            profile.save()
        return _conquest_view_xml(profile, {"terr_id_from": src_id, "terr_id_to": dst_id})

    if route == "arena_quests.reinforce":
        dst_id = bounded_int(params.get("terr_id", params.get("hex_id", 1)), 1)
        amt = bounded_int(params.get("amount", params.get("fans", 1)), 1)
        dst = _conquest_find_terr(cq, dst_id)
        avail = int(cq.get("reinforcements", 0))
        add = min(max(0, amt), avail)
        if dst and dst["owner_id"] == 0 and add > 0:
            dst["fans"] += add
            cq["reinforcements"] = avail - add
            profile.save()
        return _conquest_view_xml(profile)

    if route == "arena_quests.move":
        src_id = bounded_int(params.get("terr_id_from", params.get("hex_id_from", 1)), 1)
        dst_id = bounded_int(params.get("terr_id_to", params.get("hex_id_to", 2)), 2)
        amt = bounded_int(params.get("amount", params.get("fans", 1)), 1)
        src = _conquest_find_terr(cq, src_id)
        dst = _conquest_find_terr(cq, dst_id)
        if src and dst and src["owner_id"] == 0 and dst["owner_id"] == 0:
            move_fans = min(max(0, amt), max(0, src["fans"] - 1))
            src["fans"] -= move_fans
            dst["fans"] += move_fans
            profile.save()
        return _conquest_view_xml(profile)

    if route in ("arena_quests.sim", "arena_quests.do_sim"):
        src_id = bounded_int(params.get("terr_id_from", params.get("hex_id_from", 1)), 1)
        dst_id = bounded_int(params.get("terr_id_to", params.get("hex_id_to", 5)), 5)
        src = _conquest_find_terr(cq, src_id)
        dst = _conquest_find_terr(cq, dst_id)
        atk_score = 0
        def_score = 0
        if src and dst and src["owner_id"] == 0 and src["fans"] > 1:
            atk_fans = src["fans"] - 1
            def_fans = max(1, dst["fans"])
            rng = random.Random(src_id * 97 + dst_id * 31 + int(cq.get("turn", 1)))
            while atk_fans > 0 and def_fans > 0:
                if rng.random() * (atk_fans + def_fans) <= atk_fans * 1.1:
                    def_fans -= 1
                    atk_score += 1
                else:
                    atk_fans -= 1
                    def_score += 1
            if def_fans <= 0:
                dst["owner_id"] = 0
                dst["fans"] = max(1, atk_fans)
                src["fans"] = 1
                _add_stubs(profile, 50)
            else:
                dst["fans"] = max(1, def_fans)
                src["fans"] = 1
            profile.save()
        return _conquest_view_xml(profile, {
            "attacker_id": src_id,
            "defender_id": dst_id,
            "attacker_score": atk_score,
            "defender_score": def_score,
        })

    if route in ("arena_quests.get_connected_terr", "arena_quests.get_connected_capital"):
        tid = bounded_int(params.get("terr_id", params.get("hex_id", 1)), 1)
        t = _conquest_find_terr(cq, tid)
        nbs = t["neighbors"] if t else []
        rows = "".join(elem("con", {"id": nid}) for nid in nbs)
        return elem("connected", {"count": len(nbs)}, rows)

    if route == "arena_quests.def_cards":
        return elem("def_cards", {"count": 0})

    if route in ("arena_quests.def_pick", "arena_quests.fight", "arena_quests.challenge_team_view", "arena_quests.steal_fans_view"):
        return _conquest_view_xml(profile, {"status": "ok"})

    return None


# ---------------------------------------------------------------------------
# Battle Royale / Gauntlet (arena_gauntlet.* + arena_squad.*)
# ---------------------------------------------------------------------------
GAUNTLET_PRICE = 1500


def _default_gauntlet_state():
    return {
        "active": False,
        "entry_paid": False,
        "wins": 0,
        "losses": 0,
        "draft_state": 0,  # 0..25
        "pick_pool": [],
        "squad": [],
        "rewards_claimed": [],
    }


def _ensure_gauntlet_state(profile):
    st = profile.data.get("gauntlet")
    if not isinstance(st, dict):
        st = _default_gauntlet_state()
        profile.data["gauntlet"] = st
    return st


def _roll_gauntlet_picks(round_idx, roster_players=None, seed=None):
    rng = random.Random(seed if seed is not None else (round_idx * 7919 + 16))
    pool = list(roster_players or [])
    if not pool:
        return []
    # Mix tiers by round (rounds 0, 5, 10 guaranteed Diamond/Gold)
    if round_idx in (0, 1):
        cand = [p for p in pool if int(p.get("ovr", 0)) >= 90] or pool
    elif round_idx in (2, 3, 4):
        cand = [p for p in pool if 85 <= int(p.get("ovr", 0)) < 93] or pool
    elif round_idx < 14:
        cand = [p for p in pool if 78 <= int(p.get("ovr", 0)) < 85] or pool
    else:
        cand = [p for p in pool if 68 <= int(p.get("ovr", 0)) < 78] or pool
    rng.shuffle(cand)
    return cand[:4]


def _gauntlet_pick_xml(card):
    rpid = int(card.get("roster_player_id", card.get("id", 0)))
    handle = str(card.get("actionshot_handle", ""))
    attrs = {
        "id": int(card.get("id", rpid)),
        "roster_player_id": rpid,
        "actionshot_handle": handle,
        "actionshot_id": int(card.get("actionshot_id", rpid)),
        "first_name": card.get("first_name", ""),
        "last_name": card.get("last_name", ""),
        "name": card.get("name", ""),
        "position": card.get("display_position", card.get("position", "")),
        "ovr": int(card.get("ovr", 75)),
        "rarity_id": min(4, max(0, int(card.get("rarity_id", 1)))),
        "series_id": int(card.get("series_id", 1337)),
        "i_am_legend": _bool_str(bool(card.get("i_am_legend", False))),
        "team_id": int(card.get("team_id", 0)),
    }
    if handle:
        attrs["has_actionshot"] = "true"
    return elem("card", attrs)


def _gauntlet_rewards_xml(wins):
    milestones = (
        (2, "Standard Pack", 10081, 0),
        (6, "Gold Player Card", 0, 1500),
        (12, "Diamond Player Card", 0, 5000),
        (20, "Legend Diamond Reward", 0, 15000),
    )
    rows = "".join(
        elem("reward", {
            "wins": req_w,
            "name": name,
            "pack_id": pid,
            "stubs": stubs,
            "unlocked": _bool_str(wins >= req_w),
        })
        for req_w, name, pid, stubs in milestones
    )
    return elem("rewards", {"wins": wins, "count": len(milestones)}, rows)


def _handle_gauntlet_route(route, profile, params, roster_players=None):
    st = _ensure_gauntlet_state(profile)

    if route == "arena_gauntlet.get_gauntlet_price":
        return elem("gauntlet_price", {"price": GAUNTLET_PRICE, "gauntlet_price": GAUNTLET_PRICE})

    if route == "arena_gauntlet.pay_gauntlet":
        if int(profile.stubs) < GAUNTLET_PRICE:
            return elem("gauntlet", {"status": "insufficient_stubs", "success": "false", "stubs": int(profile.stubs), "gauntlet_price": GAUNTLET_PRICE})
        _add_stubs(profile, -GAUNTLET_PRICE)
        st.update({
            "active": True,
            "entry_paid": True,
            "wins": 0,
            "losses": 0,
            "draft_state": 0,
            "squad": [],
            "rewards_claimed": [],
            "pick_pool": _roll_gauntlet_picks(0, roster_players, seed=_next_id(profile)),
        })
        profile.save()
        picks_xml = "".join(_gauntlet_pick_xml(c) for c in st["pick_pool"])
        return elem("gauntlet", {
            "status": "ok",
            "success": "true",
            "active": "true",
            "draft_state": 0,
            "wins": 0,
            "losses": 0,
            "stubs": int(profile.stubs),
            "gauntlet_price": GAUNTLET_PRICE,
        }, picks_xml)

    if route == "arena_squad.delete_gauntlet":
        profile.data["gauntlet"] = _default_gauntlet_state()
        profile.save()
        return elem("gauntlet", {"status": "deleted", "active": "false", "draft_state": 0, "wins": 0})

    if route == "arena_squad.view_picks":
        if not st.get("pick_pool") and int(st.get("draft_state", 0)) < 25:
            st["pick_pool"] = _roll_gauntlet_picks(int(st.get("draft_state", 0)), roster_players)
            profile.save()
        picks_xml = "".join(_gauntlet_pick_xml(c) for c in st.get("pick_pool", []))
        return elem("arena_lineups", {
            "draft_state": int(st.get("draft_state", 0)),
            "wins": int(st.get("wins", 0)),
            "losses": int(st.get("losses", 0)),
            "count": len(st.get("pick_pool", [])),
        }, picks_xml)

    if route == "arena_squad.pick_card":
        picked_id = bounded_int(params.get("item_mlb_player_id", params.get("roster_id", params.get("id", 0))), 0)
        pool = st.get("pick_pool", [])
        chosen = next((c for c in pool if int(c.get("id", c.get("roster_player_id", 0))) == picked_id), None)
        if chosen is None and pool:
            chosen = pool[0]
        if chosen is not None:
            st.setdefault("squad", []).append(chosen)
            st["draft_state"] = int(st.get("draft_state", 0)) + 1
            if st["draft_state"] >= 25:
                st["pick_pool"] = []
            else:
                st["pick_pool"] = _roll_gauntlet_picks(st["draft_state"], roster_players, seed=st["draft_state"] * 31 + picked_id)
            profile.save()
        picks_xml = "".join(_gauntlet_pick_xml(c) for c in st.get("pick_pool", []))
        return elem("arena_lineups", {
            "draft_state": int(st.get("draft_state", 0)),
            "wins": int(st.get("wins", 0)),
            "losses": int(st.get("losses", 0)),
            "count": len(st.get("pick_pool", [])),
        }, picks_xml)

    if route == "arena_squad.view_rewards":
        return _gauntlet_rewards_xml(int(st.get("wins", 0)))

    return None


# ---------------------------------------------------------------------------
# Unified Game Routes (mlb_game.*) & History
# ---------------------------------------------------------------------------
def _mlb_game_list_xml(profile, params=None):
    games = list(reversed(profile.data.get("games", []) or []))
    type_filter = str((params or {}).get("type_filter", "") or "").strip().lower()
    if type_filter and type_filter not in ("all", "0"):
        games = [g for g in games if type_filter in str(g.get("game_type", "")).lower()]
    page = max(1, bounded_int((params or {}).get("page", 1), 1, minimum=1))
    per_page = max(1, min(50, bounded_int((params or {}).get("per_page", 20), 20, minimum=1)))
    start = (page - 1) * per_page
    slice_games = games[start:start + per_page]
    total_pages = max(1, (len(games) + per_page - 1) // per_page) if games else 1

    team = profile.data.get("team", {}) or {}
    my_h = int(team.get("primary_hue", 210))
    my_s = int(team.get("primary_saturation", 80))
    my_b = int(team.get("primary_brightness", 70))

    rows = []
    for g in slice_games:
        gid = int(g.get("id", 0))
        rows.append(elem("game", {
            "id": gid,
            "mlb_game_id": gid,
            "game_id": gid,
            "game_type": g.get("game_type", "VS_CPU"),
            "home_player_id": int(g.get("home_player_id", profile.player_id)),
            "away_player_id": int(g.get("away_player_id", 20001)),
            "home_name": g.get("home_name", team.get("name", "Dynasty")),
            "away_name": g.get("away_name", g.get("remote_user", "CPU")),
            "home_score": int(g.get("my_runs", 0)),
            "away_score": int(g.get("opp_runs", 0)),
            "home_color_h": my_h,
            "home_color_s": my_s,
            "home_color_b": my_b,
            "away_color_h": 0,
            "away_color_s": 0,
            "away_color_b": 80,
            "created_at": g.get("timestamp", _now_iso()),
            "won": _bool_str(bool(g.get("won", False))),
        }))
    return elem("games", {"count": len(slice_games), "total_pages": total_pages, "page": page}, "".join(rows))


def _mlb_game_details_xml(profile, params=None):
    gid = bounded_int((params or {}).get("mlb_game_id", (params or {}).get("game_id", (params or {}).get("id", 0))), 0)
    games = profile.data.get("games", []) or []
    g = next((x for x in games if int(x.get("id", 0)) == gid), games[-1] if games else {})
    return elem(
        "game_details",
        {
            "id": int(g.get("id", gid)),
            "mlb_game_id": int(g.get("id", gid)),
            "game_id": int(g.get("id", gid)),
            "home_score": int(g.get("my_runs", 0)),
            "away_score": int(g.get("opp_runs", 0)),
        },
        elem("batting_stats", {"count": 0})
        + elem("pitching_stats", {"count": 0})
        + elem("batting_totals", {"ab": 0, "h": int(g.get("my_hits", 0)), "r": int(g.get("my_runs", 0)), "rbi": int(g.get("my_runs", 0)), "avg": ".000"})
        + elem("pitching_totals", {"ip": "9.0", "h": int(g.get("opp_hits", 0)), "er": int(g.get("opp_runs", 0)), "era": "0.00"})
        + elem("pinch_hitters", {"count": 0})
        + elem("pinch_runners", {"count": 0})
        + elem("highlights", {"count": 0})
        + elem("game_log", text=str(g.get("summary_text", ""))),
    )


# ---------------------------------------------------------------------------
# Main MLB 16 Route Dispatcher Hook
# ---------------------------------------------------------------------------
def handle_mlb16_dd_route(route, profile, params, files, catalog_items=None, roster_players=None, item_metadata_xml=""):
    """Return inner XML string if handled as an MLB 16-specific route, else None."""
    # --- Show Shop ---
    if route == "show_shop_product.view":
        flt = str(params.get("filter", "") or "").strip().upper()
        if flt == "RTTS":
            items = SHOW_SHOP_RTTS_PRODUCTS
        elif flt == "FRANCHISE":
            items = SHOW_SHOP_FRAN_PRODUCTS
        else:
            items = SHOW_SHOP_PRODUCTS
        rows = "".join(_product_xml(p) for p in items)
        return elem("products", {"count": len(items), "stubs": int(profile.stubs)}, rows)

    if route == "show_shop_product.view_psn":
        return elem("products", {"count": 0, "stubs": int(profile.stubs)})

    if route == "show_shop_product.buy":
        pid = bounded_int(params.get("product_id", params.get("id", params.get("purchase_id", 10081))), 10081)
        prod = SHOW_SHOP_ALL_BY_ID.get(pid) or next(
            (p for p in SHOW_SHOP_PRODUCTS if int(p["product_enum_value"]) == pid),
            SHOW_SHOP_PRODUCTS[0],
        )
        quantity = max(1, bounded_int(params.get("quantity", 1), 1, minimum=1, maximum=99))
        total_cost = int(prod["cost"]) * quantity
        if int(profile.stubs) < total_cost:
            return elem("purchase_id", {
                "id": 0,
                "status": "insufficient_stubs",
                "success": "false",
                "stubs": int(profile.stubs),
                "cost": total_cost,
            })
        _add_stubs(profile, -total_cost)
        packs_granted = 0
        if int(prod["product_enum"]) == 400:
            packs_granted = int(prod.get("count", 1)) * quantity
            _add_pack_to_profile(profile, prod, qty=packs_granted)
        purchase_id = _next_id(profile)
        profile.save()
        return elem("purchase_id", {
            "id": purchase_id,
            "purchase_id": purchase_id,
            "status": "ok",
            "success": "true",
            "product_id": prod["id"],
            "cost": total_cost,
            "stubs": int(profile.stubs),
            "name": prod["name"],
            "packs_granted": packs_granted,
        })

    if route in ("show_shop_product.purchase_complete", "show_shop_product.redeem"):
        return elem("purchase", {"status": "ok", "success": "true", "stubs": int(profile.stubs)})

    # --- Card Collection & Quick Sell ---
    if route == "inventory.view_collection":
        filter_series = bounded_int(params.get("filter_series", -1), -1, minimum=-1)
        filter_type = bounded_int(params.get("type_id", -1), -1, minimum=-1)
        filter_team = bounded_int(params.get("team_id", -1), -1, minimum=-1)
        inv = profile.data.get("inventory", {}) or {}
        rows = []
        if filter_type in (-1, 0):
            for cid_s, card in inv.items():
                if not isinstance(card, dict):
                    continue
                ser = int(card.get("series_id", 10003 if card.get("i_am_legend") else 1337))
                if filter_series >= 0 and ser != filter_series:
                    continue
                tid = int(card.get("team_id", 0))
                if filter_team >= 0 and tid != filter_team:
                    continue
                rpid = int(card.get("roster_player_id", cid_s))
                handle = str(card.get("actionshot_handle", ""))
                item_attrs = {
                    "id": int(card.get("id", cid_s)),
                    "item_id": int(card.get("id", cid_s)),
                    "roster_player_id": rpid,
                    "actionshot_handle": handle,
                    "actionshot_id": int(card.get("actionshot_id", rpid)),
                    "type_id": 0,
                    "series_id": ser,
                    "name": card.get("name", f"{card.get('first_name', '')} {card.get('last_name', '')}").strip(),
                    "position": card.get("display_position", card.get("position", "")),
                    "ovr": int(card.get("ovr", 70)),
                    "rarity_id": min(4, max(0, int(card.get("rarity_id", 0)))),
                    "team_id": tid,
                    "i_am_legend": _bool_str(bool(card.get("i_am_legend", False))),
                    "quantity": int(card.get("quantity", 1)),
                    "quick_sell_value": _quick_sell_value(card),
                }
                if handle:
                    item_attrs["has_actionshot"] = "true"
                rows.append(elem("item", item_attrs))
        return elem("items", {"count": len(rows)}, "".join(rows))

    if route == "inventory.quick_sell":
        is_preview = _truthy(params.get("is_preview", "0"))
        item_id = bounded_int(params.get("item_id", params.get("id", 0)), 0)
        qty = max(1, bounded_int(params.get("quantity", 1), 1, minimum=1))
        inv = profile.data.get("inventory", {}) or {}
        card = inv.get(str(item_id))
        if card is not None and item_id != -1:
            owned_qty = max(1, int(card.get("quantity", 1)))
            sell_qty = min(qty, owned_qty)
            earned = sell_qty * _quick_sell_value(card)
            if not is_preview:
                if sell_qty >= owned_qty:
                    inv.pop(str(item_id), None)
                else:
                    card["quantity"] = owned_qty - sell_qty
                _add_stubs(profile, earned)
                profile.save()
            return elem("sale", {
                "items_sold": sell_qty,
                "stubs_earned": earned,
                "is_preview": _bool_str(is_preview),
                "stubs": int(profile.stubs),
            })
        return elem("sale", {"items_sold": 0, "stubs_earned": 0, "is_preview": _bool_str(is_preview), "stubs": int(profile.stubs)})

    if route == "item.view_player":
        pid = bounded_int(params.get("item_player_id", params.get("roster_player_id", params.get("id", 0))), 0)
        card = (profile.data.get("inventory", {}) or {}).get(str(pid))
        if card is None and roster_players:
            card = next((p for p in roster_players if int(p.get("roster_player_id", p.get("id", 0))) == pid), None)
        if card is None:
            return elem("player", {"id": pid, "roster_player_id": pid})
        rpid = int(card.get("roster_player_id", pid))
        handle = str(card.get("actionshot_handle", ""))
        p_attrs = {
            "id": int(card.get("id", pid)),
            "roster_player_id": rpid,
            "actionshot_handle": handle,
            "actionshot_id": int(card.get("actionshot_id", rpid)),
            "first_name": card.get("first_name", ""),
            "last_name": card.get("last_name", ""),
            "position": card.get("display_position", card.get("position", "")),
            "ovr": int(card.get("ovr", 70)),
            "rarity_id": min(4, max(0, int(card.get("rarity_id", 0)))),
            "series_id": int(card.get("series_id", 1337)),
            "i_am_legend": _bool_str(bool(card.get("i_am_legend", False))),
            "team_id": int(card.get("team_id", 0)),
        }
        if handle:
            p_attrs["has_actionshot"] = "true"
        return elem("player", p_attrs) + elem("appearance_names") + elem("attribute_names")

    # --- Unified MLB Game & Deserter ---
    if route == "mlb_game.create":
        norm_params = dict(params or {})
        if "stats[b_runs]" not in norm_params:
            if "my_runs" in norm_params:
                norm_params["stats[b_runs]"] = norm_params["my_runs"]
            elif "home_score" in norm_params:
                norm_params["stats[b_runs]"] = norm_params["home_score"]
        if "stats[opp_b_runs]" not in norm_params:
            if "opp_runs" in norm_params:
                norm_params["stats[opp_b_runs]"] = norm_params["opp_runs"]
            elif "away_score" in norm_params:
                norm_params["stats[opp_b_runs]"] = norm_params["away_score"]
        if "stats[b_hits]" not in norm_params and "my_hits" in norm_params:
            norm_params["stats[b_hits]"] = norm_params["my_hits"]
        if "stats[opp_b_hits]" not in norm_params and "opp_hits" in norm_params:
            norm_params["stats[opp_b_hits]"] = norm_params["opp_hits"]
        is_complete = _truthy(norm_params.get("is_complete", "0")) or ("stats[b_runs]" in norm_params)
        entry = profile.record_game(norm_params, files, settle=is_complete)
        if is_complete:
            _award_captain_xp(profile, xp_gain=300 if entry.get("won") else 150, ticket_gain=30 if entry.get("won") else 15)
            profile.save()
        gid = int(entry["id"])
        return elem("mlb_game", {
            "id": gid,
            "mlb_game_id": gid,
            "game_id": gid,
            "status": "complete" if is_complete else "created",
            "reward_stubs": int(entry.get("reward_stubs", 0)),
            "stubs": int(profile.stubs),
            "tickets": int(profile.tickets),
            "rating": int(profile.data.get("rating", 1500)),
            "wins": int(profile.data.get("wins", 0)),
            "losses": int(profile.data.get("losses", 0)),
        })

    if route in ("mlb_game.view", "player_archive.history"):
        return _mlb_game_list_xml(profile, params)

    if route == "mlb_game.view_details":
        return _mlb_game_details_xml(profile, params)

    if route in ("player.deserter", "player.deserter_check"):
        return elem("player", {"is_deserter": 0, "penalty": 0})

    # --- Captains / Factions ---
    if route == "faction.view":
        return _faction_view_xml(profile, params)

    if route == "faction.view_store":
        return _faction_store_xml(profile, params, roster_players)

    if route == "faction.purchase_product":
        return _faction_purchase_xml(profile, params, roster_players)

    # --- Missions (mlb_quest.*) ---
    if route == "mlb_quest.view":
        return _missions_view_xml(profile, params)

    if route in ("mlb_quest.advance", "mlb_quest.complete"):
        return _mission_advance_xml(profile, params)

    # --- Conquest (arena_quests.*) ---
    if route.startswith("arena_quests."):
        return _handle_conquest_route(route, profile, params)

    # --- Battle Royale / Gauntlet ---
    if route == "arena_squad.view_lineup" and str((params or {}).get("squad_type", "")).strip().lower() == "gaunt":
        st = _ensure_gauntlet_state(profile)
        squad_xml = "".join(_gauntlet_pick_xml(c) for c in st.get("squad", []))
        return elem("arena_lineups", {
            "squad_type": "gaunt",
            "draft_state": int(st.get("draft_state", 0)),
            "wins": int(st.get("wins", 0)),
            "losses": int(st.get("losses", 0)),
            "count": len(st.get("squad", [])),
        }, squad_xml)

    if route.startswith("arena_gauntlet.") or route in (
        "arena_squad.delete_gauntlet", "arena_squad.view_picks", "arena_squad.pick_card", "arena_squad.view_rewards"
    ):
        return _handle_gauntlet_route(route, profile, params, roster_players)

    # --- Miscellaneous MLB 16 DD routes ---
    if route == "arena_player.view":
        pid = bounded_int(params.get("id", params.get("arena_player_id", 0)), 0)
        card = (profile.data.get("inventory", {}) or {}).get(str(pid))
        return elem("arena_player", {"id": pid, "name": (card or {}).get("name", ""), "ovr": int((card or {}).get("ovr", 70))})

    if route == "arena_player.update_active_roster":
        return elem("arena_players", {"status": "ok"})

    if route == "arena_player_stats.view":
        return elem("leaderboard", {"count": 0, "page": 1, "total_pages": 1})

    if route == "arena_matchups.list":
        return elem("list", {"count": 0, "page": 1, "total_pages": 1})

    if route == "arena_team.overview":
        return elem("arena_team", {
            "id": int(profile.player_id),
            "name": profile.data.get("team", {}).get("name", "Dynasty"),
            "wins": int(profile.data.get("wins", 0)),
            "losses": int(profile.data.get("losses", 0)),
            "rating": int(profile.data.get("rating", 1500)),
            "stubs": int(profile.stubs),
            "tickets": int(profile.tickets),
        })

    if route == "arena_team.destroy":
        profile.data.setdefault("team", {})["created"] = False
        profile.save()
        return elem("arena_team", {"status": "destroyed"})

    if route == "arena_team.view_friend_challenge":
        return elem("challenge", {"count": 0})

    if route in ("arena_team_season.view", "arena_team_season.last_season"):
        return elem("arena_team_season", {
            "wins": int(profile.data.get("wins", 0)),
            "losses": int(profile.data.get("losses", 0)),
            "rating": int(profile.data.get("rating", 1500)),
        })

    if route in ("arena_records.view", "arena_hall_of_fame.view", "arena_events.view"):
        return elem(route.split(".")[0], {"count": 0})

    if route in ("leaderboard.view_arena_players", "leaderboard.view_arena_teams"):
        return elem("leaderboard", {"count": 0, "page": 1, "total_pages": 1})

    if route == "live_games.arena_cpu_roster":
        return elem("roster", {"count": 0})

    if route in ("announcement.list_billboard_images", "announcement.list_main_menu_images"):
        return elem("announcements", {"count": 0})

    if route == "mlb_players.player_changes":
        return elem("player_changes", {"count": 0})

    if route == "server.select":
        return elem("server", {"status": "ok", "address": "127.0.0.1"})

    if route == "trophy.list":
        return elem("trophies", {"count": 0})

    return None
