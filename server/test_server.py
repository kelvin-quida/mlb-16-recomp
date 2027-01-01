"""Unit and end-to-end loopback tests for MLB 16: The Show (BCUS01089) DD server."""

import base64
import json
import random
import socket
import struct
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

SERVER_DIR = Path(__file__).resolve().parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from dd import _resolve_skill_tier, _roll_weighted_postgame_cards, load_catalog_items, load_item_metadata_xml
from fls import AES256ECB, frame_packet
from rosters import RosterStore
from routes import KNOWN_ROUTES
from server import create_server
from xml_proto import MLB16_DEFAULT_FLS_KEY, ServiceRegistry

CONTENT_DIR = SERVER_DIR / "content"


def _make_ticket_b64(online_id="TestPlayer16"):
    buf = bytearray(256)
    magic = b"MLB16LOCAL\x00TICKET"
    buf[:len(magic)] = magic
    raw_id = online_id.encode("utf-8")[:16]
    buf[32:32 + len(raw_id)] = raw_id
    svc = b"UP9000-BCUS01089_00"
    buf[64:64 + len(svc)] = svc
    return base64.b64encode(bytes(buf)).decode("ascii")


def _http_req(base_url, path, method="GET", params=None, headers=None):
    url = base_url + path
    data = None
    hdrs = dict(headers or {})
    if params:
        encoded = urllib.parse.urlencode(params)
        if method == "GET":
            url += ("&" if "?" in url else "?") + encoded
        else:
            data = encoded.encode("utf-8")
            hdrs.setdefault("Content-Type", "application/x-www-form-urlencoded")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    with urllib.request.urlopen(req, timeout=5) as resp:
        return resp.status, dict(resp.headers), resp.read()


class TestMLB16Assets(unittest.TestCase):
    def test_services_xml_routes(self):
        self.assertEqual(len(KNOWN_ROUTES), 345)
        svc_path = CONTENT_DIR / "services.xml"
        if not svc_path.is_file():
            self.skipTest("services.xml not extracted")
        reg = ServiceRegistry(known_routes=KNOWN_ROUTES, services_xml=svc_path)
        self.assertGreaterEqual(reg.loaded_count, 340)
        self.assertEqual(reg.resolve("/arena_quests/view.xml"), "arena_quests.view")
        self.assertEqual(reg.resolve("/factions/view_store.xml"), "faction.view_store")
        self.assertEqual(reg.resolve("/show_shop_products/view.xml"), "show_shop_product.view")
        self.assertEqual(reg.resolve("/inventories/quick_sell.xml"), "inventory.quick_sell")

    def test_be59_roster_and_legends(self):
        if not (CONTENT_DIR / "live_roster.zip").is_file():
            self.skipTest("live_roster.zip not extracted")
        rs = RosterStore(CONTENT_DIR)
        players = rs.load_players()
        self.assertGreater(len(players), 1200)
        legends = [p for p in players if p.get("i_am_legend")]
        self.assertEqual(len(legends), 55)
        for p in legends:
            self.assertEqual(p["series_id"], 10003)
            self.assertIn(p["rarity_id"], range(5))

        by_name = {p["name"]: p for p in players}
        trout = by_name["Mike Trout"]
        self.assertEqual(trout["ovr"], 99)
        self.assertEqual(trout["bats"], "R")
        self.assertEqual(trout["throws"], "R")
        self.assertEqual(trout["series_id"], 1337)
        self.assertEqual(trout["season_2015"]["hr"], 41)
        self.assertEqual(trout["actionshot_id"], 14687)
        self.assertEqual(trout["actionshot_handle"], "Trout_Mike")

        kershaw = by_name["Clayton Kershaw"]
        self.assertEqual(kershaw["ovr"], 99)
        self.assertEqual(kershaw["bats"], "L")
        self.assertEqual(kershaw["throws"], "L")
        self.assertEqual(kershaw["season_2015"]["so"], 301)

        williams = by_name["Ted Williams"]
        self.assertTrue(williams["i_am_legend"])
        self.assertEqual(williams["series_id"], 10003)
        self.assertEqual(williams["career_stats"]["hr"], 521)

        # Accented surnames must normalize to ASCII actionshot_handle matching MLBPS3_ROM.WAD
        self.assertEqual(by_name["Eduardo Nuñez"]["actionshot_handle"], "Nunez_Eduardo")
        self.assertEqual(by_name["Brayan Peña"]["actionshot_handle"], "Pena_Brayan")
        for p in players:
            h = p.get("actionshot_handle", "")
            self.assertTrue(h.isascii(), f"Non-ASCII actionshot_handle for {p['name']!r}: {h!r}")

    def test_item_data_client_and_builtin_stadiums(self):
        if not (CONTENT_DIR / "item_data_client.xml").is_file():
            self.skipTest("item_data_client.xml not extracted")
        items = load_catalog_items(CONTENT_DIR)
        stadiums = [it for it in items if it["type_id"] == 1]
        equip = [it for it in items if it["type_id"] == 2]
        sponsors = [it for it in items if it["type_id"] == 3]
        self.assertEqual(len(stadiums), 66)
        self.assertGreaterEqual(len(equip), 100)
        self.assertGreaterEqual(len(sponsors), 20)

        # Missing/mismatched item_data_client.xml texture names must be remapped to real disc textures
        missing_eq_tex = {
            "fg2_wil_a2000", "fg3_wil_a2k", "quitdisconnect",
            "ritual_fourleaf", "ritual_undershirt", "ritual_trophy",
            "ritual_loner", "ritual_message", "ritual_blackbristle",
            "ritual_candlelight", "ritual_pouch", "ritual_minuteman",
            "ritual_solitaire",
        }
        eq_by_id = {it["id"]: it for it in equip}
        for it in equip:
            self.assertNotIn(it["texture_name"].lower(), missing_eq_tex)
        self.assertEqual(eq_by_id[10136]["texture_name"], "ritual_rabbitfoot")
        self.assertEqual(eq_by_id[10037]["texture_name"], "fg1_wil_a2000")
        self.assertEqual(eq_by_id[10038]["texture_name"], "fg2_wil_a2k")
        self.assertEqual(eq_by_id[10197]["texture_name"], "ritual_disconnect")
        for it in sponsors:
            self.assertFalse(it["texture_name"].lower().startswith("logo_"), it["texture_name"])
            self.assertTrue(
                it["texture_name"].endswith("_logo") or it["texture_name"] == "franklin_logo_white",
                it["texture_name"],
            )
        for it in stadiums:
            self.assertEqual(it["texture_name"], "stadium_itemcard")
        meta_xml = load_item_metadata_xml(CONTENT_DIR)
        for tag in ("<types", "<serieses", "<rarities", "<brands", "<slot_types", "<specials", "<attribute_types", "<partnership_bonuses"):
            self.assertIn(tag, meta_xml)


class TestMLB16ServerEndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.httpd, self.state = create_server(
            host="127.0.0.1",
            port=0,
            fls_port=0,
            profile_dir=self.tmp.name,
            profile_name="test_mlb16",
            online_id="TestPlayer16",
            stubs=10000,
            tickets=500,
            services_xml=(CONTENT_DIR / "services.xml") if (CONTENT_DIR / "services.xml").is_file() else None,
            roster_source=CONTENT_DIR if CONTENT_DIR.is_dir() else None,
        )
        self.port = self.httpd.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.fls_server.shutdown()
        self.httpd.server_close()
        self.tmp.cleanup()

    def _call_xml(self, path, method="POST", params=None):
        st, hdrs, body = _http_req(self.base, path, method=method, params=params)
        self.assertEqual(st, 200)
        root = ET.fromstring(body)
        self.assertEqual(root.findtext("./status/id"), "0")
        return root.find("./response"), hdrs

    def test_health_and_fls_handshake(self):
        st, _h, body = _http_req(self.base, "/health")
        self.assertEqual(st, 200)
        data = json.loads(body)
        self.assertTrue(data["ok"])
        self.assertEqual(data["title"], "BCUS01089")

        # Test 989FLS AES-256-ECB Hello handshake
        cipher = AES256ECB(MLB16_DEFAULT_FLS_KEY)
        hello = b'<?xml version="1.0" encoding="utf-8"?><message layer="989fls"><Hello username="TestPlayer16"/></message>'
        with socket.create_connection(("127.0.0.1", self.httpd.fls_server.port), timeout=5) as s:
            s.sendall(frame_packet(cipher, hello))
            hdr = s.recv(2)
            ln = struct.unpack(">H", hdr)[0]
            ct = s.recv((ln + 15) & ~15)
            plain = cipher.decrypt(ct).rstrip(b"\x00")
            self.assertIn(b"<Hello/>", plain)

    def test_login_daily_team_and_equip_13_slots(self):
        resp, _ = self._call_xml("/mlb_login.login", params={"ticket": _make_ticket_b64("TestPlayer16")})
        self.assertEqual(resp.find("./login_data").attrib["username"], "TestPlayer16")

        daily, _ = self._call_xml("/mlb_login.check_daily")
        self.assertIsNotNone(daily)
        login_data = daily.find("./login_data")
        self.assertIsNotNone(login_data)
        self.assertEqual(login_data.attrib.get("stamps"), "1")
        self.assertEqual(login_data.attrib.get("login_stamp_index"), "0")
        reset_str = login_data.attrib.get("time_till_daily_reset", "")
        self.assertTrue(reset_str and reset_str != "0" and "MIN" in reset_str)
        self.assertEqual(login_data.attrib.get("reward_pack_texture_name"), "16_standardpack")
        self.assertEqual(login_data.attrib.get("loyalty_reward_tab"), "0")
        daily_items = daily.findall("./items/item")
        self.assertGreaterEqual(len(daily_items), 1)
        self.assertTrue(int(daily_items[0].attrib.get("actionshot_id", "0")) > 0)
        self.assertTrue(bool(daily_items[0].attrib.get("actionshot_handle", "")))
        self.assertIn(daily_items[0].attrib.get("is_hitter"), ("0", "1"))
        self.assertGreater(int(daily_items[0].attrib.get("pitch_velocity", "0")), 0)
        self.assertGreater(int(daily_items[0].attrib.get("pitch_control", "0")), 0)
        self.assertGreater(int(daily_items[0].attrib.get("pitch_movement", "0")), 0)

        # Next day claim advances login_stamp_index to 1
        self.state.profile.data["daily_login"]["last_claim_date"] = "2000-01-01"
        daily2, _ = self._call_xml("/mlb_login.check_daily")
        ld2 = daily2.find("./login_data")
        self.assertEqual(ld2.attrib.get("stamps"), "2")
        self.assertEqual(ld2.attrib.get("login_stamp_index"), "1")

        # Billboard images endpoint uses <images total="0"/>
        bb_r, _ = self._call_xml("/announcement.list_billboard_images")
        bb_imgs = bb_r.find("./images")
        self.assertIsNotNone(bb_imgs)
        self.assertEqual(bb_imgs.attrib.get("total"), "0")

        self._call_xml("/arena_team.create", params={"name": "Sluggers", "location": "Austin"})
        # Verify logo always returns 200 OK with body + ETag (even when If-None-Match matches):
        # MLB 16's func_00722F20 skips cellHttpResponseGetStatusCode on recvd == 0 and stalls 30s on 304.
        st1, h1, b1 = _http_req(self.base, f"/arena_teams_data/{self.state.profile.player_id}/logo0.bin")
        self.assertEqual(st1, 200)
        self.assertGreater(len(b1), 0)
        etag = h1.get("ETag")
        self.assertTrue(etag)
        st2, h2, b2 = _http_req(self.base, f"/arena_teams_data/{self.state.profile.player_id}/logo0.bin", headers={"If-None-Match": etag})
        self.assertEqual(st2, 200)
        self.assertGreater(len(b2), 0)
        self.assertEqual(b2, b1)
        self.assertEqual(h2.get("ETag"), etag)

        # Verify 13 equipment slots returned by arena_player.view_items (0-based item_id_0..item_id_12, -1 = empty)
        items_r, _ = self._call_xml("/arena_player.view_items")
        items_el = items_r.find("./items")
        self.assertIsNotNone(items_el)
        for s in range(13):
            self.assertEqual(items_el.attrib.get(f"item_id_{s}"), "-1")
        # Equip Hat for Bat (id=10025, slot_type_id=12 -> item_id_12)
        eq_r, _ = self._call_xml("/arena_player.equip_item", params={"item_id": 10025, "slot": 12})
        self.assertEqual(eq_r.find("./items").attrib.get("item_id_12"), "10025")
        # Unequip slot 12 -> item_id_12 resets to -1
        ueq_r, _ = self._call_xml("/arena_player.unequip_item", params={"slot": 12})
        self.assertEqual(ueq_r.find("./items").attrib.get("item_id_12"), "-1")

    def test_show_shop_collection_and_quick_sell(self):
        shop_r, _ = self._call_xml("/show_shop_product.view", method="GET")
        prods_el = shop_r.find("./products")
        self.assertIsNotNone(prods_el)
        prods = prods_el.findall("./product")
        self.assertGreaterEqual(len(prods), 6)
        self.assertEqual(int(prods_el.attrib["count"]), len(prods))
        for p in prods:
            self.assertEqual(p.attrib["product_enum"], "400")
            self.assertTrue(p.attrib["texture_name"].startswith("16_"))
            self.assertTrue(bool(p.attrib.get("psn_product_id")))

        rtts_r, _ = self._call_xml("/show_shop_product.view", method="GET", params={"filter": "RTTS"})
        rtts_prods = rtts_r.findall("./products/product")
        self.assertGreaterEqual(len(rtts_prods), 1)
        self.assertEqual(rtts_prods[0].attrib["product_enum"], "100")
        self.assertEqual(rtts_prods[0].attrib["texture_name"], "gmlogo_roadshow")

        fran_r, _ = self._call_xml("/show_shop_product.view", method="GET", params={"filter": "FRANCHISE"})
        fran_prods = fran_r.findall("./products/product")
        self.assertGreaterEqual(len(fran_prods), 1)
        self.assertEqual(fran_prods[0].attrib["product_enum"], "200")
        self.assertEqual(fran_prods[0].attrib["texture_name"], "gmlogo_franchise")

        psn_r, _ = self._call_xml("/show_shop_product.view_psn", method="GET")
        self.assertEqual(psn_r.find("./products").attrib["count"], "0")

        buy_r, _ = self._call_xml("/show_shop_product.buy", params={"product_id": 10081, "quantity": 1})
        pur = buy_r.find("./purchase_id")
        self.assertIsNotNone(pur)
        self.assertGreater(int(pur.attrib["id"]), 0)
        self.assertEqual(pur.attrib["success"], "true")
        self.assertEqual(int(pur.attrib["stubs"]), 9000)

        done_r, _ = self._call_xml("/show_shop_product.purchase_complete", params={"purchase_id": pur.attrib["id"]})
        self.assertEqual(done_r.find("./purchase").attrib["success"], "true")

        inv_r, _ = self._call_xml("/inventory.view_collection", params={"type_id": 0})
        dyn_f = inv_r.find("./dynamic_filters")
        self.assertIsNotNone(dyn_f)
        for tag in ("filter_special", "filter_type", "filter_series"):
            fel = dyn_f.find(f"./{tag}")
            self.assertIsNotNone(fel)
            for attr in (
                "opt_type", "name", "display_name", "values", "display_values",
                "tool_tip", "min_length", "max_length", "step", "default_value", "read_only",
            ):
                self.assertIn(attr, fel.attrib)
            self.assertEqual(fel.attrib["opt_type"], "enum")
            self.assertEqual(fel.attrib["read_only"], "false")

        cards = inv_r.findall("./items/item")
        self.assertGreater(len(cards), 0)
        for attr in (
            "first_name", "last_name", "display_position", "bat_hand", "throw_hand",
            "rank", "mlb_team_color", "is_hitter", "pitch_velocity", "pitch_control",
            "pitch_movement", "actionshot_handle", "actionshot_id",
        ):
            self.assertIn(attr, cards[0].attrib)
        self.assertTrue(int(cards[0].attrib.get("actionshot_id", "0")) > 0)
        self.assertTrue(bool(cards[0].attrib.get("actionshot_handle", "")))

        # Team filter merges owned and unowned roster cards (Orioles = team 0)
        ori_r, _ = self._call_xml("/inventory.view_collection", params={"filter_type": "Mlb Player", "filter_special": "0", "filter_series": "Live Series"})
        ori_cards = ori_r.findall("./items/item")
        self.assertGreater(len(ori_cards), 0)
        self.assertTrue(any(int(c.attrib.get("quantity", "0")) == 0 for c in ori_cards))

        # Stadium filter returns enriched display_* fields
        st_r, _ = self._call_xml("/inventory.view_collection", params={"filter_type": "Stadium"})
        st_items = st_r.findall("./items/item")
        self.assertGreater(len(st_items), 0)
        for attr in ("display_capacity", "display_grass", "display_elevation"):
            self.assertIn(attr, st_items[0].attrib)

        # Equipment filter returns brand_name, slot_type_name, total_attributes
        eq_r, _ = self._call_xml("/inventory.view_collection", params={"filter_type": "Equipment"})
        eq_items = eq_r.findall("./items/item")
        self.assertGreater(len(eq_items), 0)
        for attr in ("brand_name", "slot_type_name", "total_attributes"):
            self.assertIn(attr, eq_items[0].attrib)

        # Sponsorship filter returns bonus_0_name
        sp_r, _ = self._call_xml("/inventory.view_collection", params={"filter_type": "Sponsorship"})
        sp_items = sp_r.findall("./items/item")
        self.assertGreater(len(sp_items), 0)
        self.assertIn("bonus_0_name", sp_items[0].attrib)

        # Card Collection client (func_0023FE5C) sends display_values via func_0067A6CC;
        # verify filter_special resolves them and keeps default_value in values space.
        disp_ori_r, _ = self._call_xml("/inventory.view_collection", params={
            "filter_type": "MLB PLAYERS",
            "filter_special": "BALTIMORE ORIOLES",
            "filter_series": "ALL SERIES",
        })
        self.assertEqual(disp_ori_r.find("./dynamic_filters/filter_special").attrib["default_value"], "0")
        disp_ori_cards = disp_ori_r.findall("./items/item")
        self.assertGreater(len(disp_ori_cards), 0)
        self.assertTrue(all(c.attrib.get("mlb_team_id") == "0" for c in disp_ori_cards))

        disp_fa_r, _ = self._call_xml("/inventory.view_collection", params={
            "filter_type": "MLB PLAYERS",
            "filter_special": "FREE AGENTS",
            "filter_series": "ALL SERIES",
        })
        self.assertEqual(disp_fa_r.find("./dynamic_filters/filter_special").attrib["default_value"], "30")

        disp_st_r, _ = self._call_xml("/inventory.view_collection", params={
            "filter_type": "STADIUMS",
            "filter_special": "MAJOR LEAGUE",
            "filter_series": "DEFAULT SERIES",
        })
        self.assertEqual(disp_st_r.find("./dynamic_filters/filter_special").attrib["default_value"], "0")
        disp_st_items = disp_st_r.findall("./items/item")
        self.assertGreater(len(disp_st_items), 0)
        self.assertTrue(all(it.attrib.get("stadium_type_id") == "0" for it in disp_st_items))

        disp_eq_r, _ = self._call_xml("/inventory.view_collection", params={
            "filter_type": "EQUIPMENT",
            "filter_special": "BAT",
            "filter_series": "DEFAULT SERIES",
        })
        self.assertEqual(disp_eq_r.find("./dynamic_filters/filter_special").attrib["default_value"], "0")
        disp_eq_items = disp_eq_r.findall("./items/item")
        self.assertGreater(len(disp_eq_items), 0)
        self.assertTrue(all(it.attrib.get("slot_type_id") == "0" for it in disp_eq_items))

        disp_sp_r, _ = self._call_xml("/inventory.view_collection", params={
            "filter_type": "SPONSORSHIPS",
            "filter_special": "ALL SPONSORSHIPS",
            "filter_series": "DEFAULT SERIES",
        })
        self.assertEqual(disp_sp_r.find("./dynamic_filters/filter_special").attrib["default_value"], "All")

        # Stadium subtype IDs (Minor League = 5, Classic = 4) and R2/L2 rarity filters
        st_minor_r, _ = self._call_xml("/inventory.view_collection", params={
            "filter_type": "STADIUMS",
            "filter_special": "MINOR LEAGUE",
        })
        self.assertEqual(st_minor_r.find("./dynamic_filters/filter_special").attrib["default_value"], "5")
        st_minor_items = st_minor_r.findall("./items/item")
        self.assertGreater(len(st_minor_items), 0)
        self.assertTrue(all(it.attrib.get("stadium_type_id") == "5" for it in st_minor_items))

        st_classic_r, _ = self._call_xml("/inventory.view_collection", params={
            "filter_type": "STADIUMS",
            "filter_special": "CLASSIC",
        })
        self.assertEqual(st_classic_r.find("./dynamic_filters/filter_special").attrib["default_value"], "4")
        st_classic_items = st_classic_r.findall("./items/item")
        self.assertGreater(len(st_classic_items), 0)
        self.assertTrue(all(it.attrib.get("stadium_type_id") == "4" for it in st_classic_items))

        st_gold_r, _ = self._call_xml("/inventory.view_collection", params={
            "filter_type": "STADIUMS",
            "filter_series": "GOLD",
        })
        self.assertEqual(st_gold_r.find("./dynamic_filters/filter_series").attrib["default_value"], "Gold")
        st_gold_items = st_gold_r.findall("./items/item")
        self.assertGreater(len(st_gold_items), 0)
        self.assertTrue(all(it.attrib.get("rarity_id") == "3" for it in st_gold_items))

        eq_dia_r, _ = self._call_xml("/inventory.view_collection", params={
            "filter_type": "EQUIPMENT",
            "filter_special": "ALL EQUIPMENT",
            "filter_series": "DIAMOND",
        })
        self.assertEqual(eq_dia_r.find("./dynamic_filters/filter_series").attrib["default_value"], "Diamond")
        eq_dia_items = eq_dia_r.findall("./items/item")
        self.assertGreater(len(eq_dia_items), 0)
        self.assertTrue(all(it.attrib.get("rarity_id") == "4" for it in eq_dia_items))

        sp_gold_r, _ = self._call_xml("/inventory.view_collection", params={
            "filter_type": "SPONSORSHIPS",
            "filter_special": "ALL SPONSORSHIPS",
            "filter_series": "GOLD",
        })
        self.assertEqual(sp_gold_r.find("./dynamic_filters/filter_series").attrib["default_value"], "Gold")
        sp_gold_items = sp_gold_r.findall("./items/item")
        self.assertGreater(len(sp_gold_items), 0)
        self.assertTrue(all(it.attrib.get("rarity_id") == "3" for it in sp_gold_items))

        # Quick-sell ALLDUPES on single-copy card sells 0; on 2-copy card sells 1 and leaves 1
        cid = int(cards[0].attrib["id"])
        dup0_r, _ = self._call_xml("/inventory.quick_sell", params={"item_id": cid, "type_id": 0, "filter": "ALLDUPES", "is_preview": 1})
        self.assertEqual(dup0_r.find("./sale").attrib["items_sold"], "0")
        inv_dict = self.state.profile.data["inventory"]
        inv_dict[str(cid)]["quantity"] = 2
        self.state.profile.save()
        dup1_r, _ = self._call_xml("/inventory.quick_sell", params={"item_id": cid, "type_id": 0, "filter": "ALLDUPES", "is_preview": 0})
        dup1_sale = dup1_r.find("./sale")
        self.assertEqual(dup1_sale.attrib["items_sold"], "1")
        self.assertEqual(int(inv_dict[str(cid)]["quantity"]), 1)
        stubs_after_dup = int(dup1_sale.attrib["stubs"])

        # Pick a non-squad card for quick-sell ONE preview + commit
        # (and confirm single-copy in-squad card is protected)
        squad_card = next((c for c in cards if c.attrib.get("in_squad") == "1"), None)
        if squad_card is not None:
            sq_id = int(squad_card.attrib["id"])
            sq_prev, _ = self._call_xml("/inventory.quick_sell", params={"item_id": sq_id, "type_id": 0, "filter": "ONE", "is_preview": 1})
            self.assertEqual(sq_prev.find("./sale").attrib["items_sold"], "0")
        free_card = next((c for c in cards if c.attrib.get("in_squad") == "0"), None)
        if free_card is None:
            spare_id = 999901
            spare = dict(inv_dict[str(cid)])
            spare["id"] = spare_id
            spare["item_id"] = spare_id
            spare["roster_player_id"] = spare_id
            spare["quantity"] = 1
            inv_dict[str(spare_id)] = spare
            self.state.profile.save()
            free_cid = spare_id
        else:
            free_cid = int(free_card.attrib["id"])
        prev_r, _ = self._call_xml("/inventory.quick_sell", params={"item_id": free_cid, "type_id": 0, "filter": "ONE", "is_preview": 1})
        earned = int(prev_r.find("./sale").attrib["stubs_earned"])
        self.assertGreater(earned, 0)
        sell_r, _ = self._call_xml("/inventory.quick_sell", params={"item_id": free_cid, "type_id": 0, "filter": "ONE", "is_preview": 0})
        self.assertEqual(int(sell_r.find("./sale").attrib["stubs_earned"]), earned)
        self.assertEqual(int(sell_r.find("./sale").attrib["stubs"]), stubs_after_dup + earned)

        vp_r, _ = self._call_xml("/item.view_player", params={"item_player_id": cid})
        vp_el = vp_r.find("./player")
        self.assertIsNotNone(vp_el)
        for attr in ("rank", "first_name", "last_name", "attribute_names", "player_attributes"):
            self.assertIn(attr, vp_el.attrib)
        attr_names = vp_el.attrib["attribute_names"].split("|")
        for req_name in ("PLR_ATTRIBUTES", "PITCH_TYPES", "PITCHER_ATTS"):
            self.assertIn(req_name, attr_names)
        self.assertEqual(len(vp_el.attrib["player_attributes"].split("|")), len(attr_names))
        for int_attr in (
            "position", "role", "bat_hand", "throw_hand",
            "age", "height", "weight", "years_pro", "mlb_service_years",
        ):
            self.assertTrue(vp_el.attrib.get(int_attr, "").isdigit(), f"{int_attr}={vp_el.attrib.get(int_attr)!r}")

        trout_r, _ = self._call_xml("/item.view_player", params={"item_player_id": 14687})
        trout_el = trout_r.find("./player")
        self.assertIsNotNone(trout_el)
        self.assertEqual(trout_el.attrib["first_name"], "Mike")
        self.assertEqual(trout_el.attrib["last_name"], "Trout")
        self.assertEqual(trout_el.attrib["position"], "7")
        self.assertEqual(trout_el.attrib["age"], "24")
        self.assertEqual(trout_el.attrib["height"], "74")
        self.assertEqual(trout_el.attrib["weight"], "135")
        self.assertEqual(trout_el.attrib["secondary_pos_lf"], "true")
        self.assertEqual(trout_el.attrib["secondary_pos_rf"], "true")
        self.assertEqual(trout_el.attrib["secondary_pos_c"], "false")
        trout_pa = trout_el.attrib["player_attributes"].split("|")
        self.assertEqual(len(trout_pa), 7)
        self.assertEqual(trout_pa[0], "99")
        trout_plr_atts = [int(x) for x in trout_pa[4].split(",")]
        self.assertTrue(any(v > 0 for v in trout_plr_atts))

        tw_r, _ = self._call_xml("/twitter.player_feeds", params={"roster_player_id": 14687})
        self.assertIsNotNone(tw_r.find("./player_feed"))

    def test_captains_missions_conquest_br_and_mlb_game(self):
        self._call_xml("/arena_team.create", params={"name": "Sluggers", "location": "Austin"})

        # Captains / Factions
        fac_r, _ = self._call_xml("/faction.view", params={"faction_id": 2})
        self.assertEqual(fac_r.find("./factions").attrib["active_faction_id"], "2")
        fac_indices = [f.attrib.get("faction_index") for f in fac_r.findall("./factions/faction")]
        self.assertEqual(fac_indices, ["0", "1", "2", "3", "4", "5"])

        store_r, _ = self._call_xml("/faction.view_store", params={"faction_id": 2})
        fac_el = store_r.find("./faction")
        self.assertIsNotNone(fac_el)
        mission_el = fac_el.find("./mission")
        self.assertIsNotNone(mission_el)
        for attr in ("name", "description", "progress", "progress_max", "reward_tickets_amount", "completed", "total_achived"):
            self.assertIn(attr, mission_el.attrib)
            self.assertTrue(bool(mission_el.attrib[attr]))
        self.assertEqual(mission_el.attrib.get("completed"), "0")
        self.assertEqual(mission_el.attrib.get("total_achived"), "0")
        prods = fac_el.findall("./products/product")
        self.assertGreaterEqual(len(prods), 5)
        for p in prods:
            self.assertTrue(p.attrib["product_expires_at"].isdigit())
            exp_val = int(p.attrib["product_expires_at"])
            self.assertGreaterEqual(exp_val, 3600)
            self.assertLessEqual(exp_val, 7 * 86400 + 3600)
            self.assertIn("product_rank", p.attrib)
            self.assertIn("product_is_locked", p.attrib)
            self.assertNotIn("Tickets", p.attrib["product_display_cost"])
            if p.attrib.get("type_id") == "0":
                self.assertGreater(int(p.attrib.get("actionshot_id", "0")), 0)
                self.assertTrue(bool(p.attrib.get("actionshot_handle", "")))

        # Rank-locked product must fail with status_id=-1 without changing tickets or inventory
        locked_prod = next((p for p in prods if int(p.attrib.get("product_rank", "0")) > 1), None)
        self.assertIsNotNone(locked_prod)
        tickets_before_lock = int(self.state.profile.tickets)
        inv_before_lock = len(self.state.profile.data.get("inventory", {}))
        st_l, _h_l, body_l = _http_req(
            self.base,
            "/faction.purchase_product",
            method="POST",
            params={"faction_product_id": locked_prod.attrib["product_id"]},
        )
        self.assertEqual(st_l, 200)
        root_l = ET.fromstring(body_l)
        self.assertEqual(root_l.findtext("./status/id"), "-1")
        self.assertEqual(int(self.state.profile.tickets), tickets_before_lock)
        self.assertEqual(len(self.state.profile.data.get("inventory", {})), inv_before_lock)

        # Insufficient tickets must fail with status_id=-1 without changing tickets or inventory
        orig_tickets = int(self.state.profile.tickets)
        self.state.profile.data["wallet"]["tickets"] = 25
        self.state.profile.save()
        st_t, _h_t, body_t = _http_req(
            self.base,
            "/faction.purchase_product",
            method="POST",
            params={"faction_product_id": prods[0].attrib["product_id"]},
        )
        self.assertEqual(st_t, 200)
        root_t = ET.fromstring(body_t)
        self.assertEqual(root_t.findtext("./status/id"), "-1")
        self.assertEqual(int(self.state.profile.tickets), 25)
        self.assertEqual(len(self.state.profile.data.get("inventory", {})), inv_before_lock)
        self.state.profile.data["wallet"]["tickets"] = orig_tickets
        self.state.profile.save()

        # func_001C5090 sends only faction_product_id=<product_id>
        pur_r, _ = self._call_xml("/faction.purchase_product", params={"faction_product_id": prods[0].attrib["product_id"]})
        self.assertEqual(pur_r.find("./purchase").attrib["success"], "true")

        # universal_profile.view must expose cur_faction, faction_tickets, faction_0..5_level
        up_r, _ = self._call_xml("/universal_profile.view")
        up_el = up_r.find("./universal_profile")
        self.assertIsNotNone(up_el)
        self.assertEqual(up_el.attrib.get("cur_faction"), "1")
        self.assertIn("faction_tickets", up_el.attrib)
        for idx in range(6):
            self.assertIn(f"faction_{idx}_level", up_el.attrib)
            self.assertIn(f"client_faction_{idx}_xp", up_el.attrib)
        # Untouched Captain 1 at 0 XP -> level 0, 0%
        self.assertEqual(up_el.attrib.get("faction_0_level"), "0")
        self.assertEqual(up_el.attrib.get("faction_0_level_prog"), "0")
        self.assertEqual(up_el.attrib.get("level"), "0")

        # universal_profile.update must persist and deduplicate both new_tags and tutorial_screens
        up_payload = (
            '<response>'
            '<new_tags><tag name="Missions" /><tag name="Captains" /></new_tags>'
            '<tutorial_screens><screen name="ol_Captains" /></tutorial_screens>'
            '</response>'
        )
        self._call_xml("/universal_profile.update", params={"data": up_payload})
        self._call_xml("/universal_profile.update", params={"data": up_payload})
        up_after_r, _ = self._call_xml("/universal_profile.view")
        tags = [n.attrib.get("name") for n in up_after_r.findall("./new_tags/tag")]
        screens = [n.attrib.get("name") for n in up_after_r.findall("./tutorial_screens/screen")]
        self.assertEqual(tags, ["Missions", "Captains"])
        self.assertEqual(screens, ["ol_Captains"])

        # Missions: dynamic_filter, exact ol_Quests schema, preview, advance, redeem, card rewards, profile XP
        q_r, _ = self._call_xml("/mlb_quest.view")
        df_el = q_r.find("./dynamic_filter")
        self.assertIsNotNone(df_el)
        for attr in (
            "opt_type", "name", "display_name", "values", "display_values",
            "tool_tip", "min_length", "max_length", "step", "default_value", "read_only",
        ):
            self.assertIn(attr, df_el.attrib)
        self.assertEqual(df_el.attrib.get("opt_type"), "enum")
        self.assertEqual(df_el.attrib.get("name"), "filter_quest_group")
        self.assertEqual(df_el.attrib.get("default_value"), "All")
        self.assertEqual(df_el.attrib.get("read_only"), "false")
        self.assertIn("Starter", df_el.attrib.get("values", ""))
        self.assertIn("STARTER", df_el.attrib.get("display_values", ""))

        # Filter by category
        qf_r, _ = self._call_xml("/mlb_quest.view", params={"filter_quest_group": "Starter"})
        self.assertEqual(qf_r.find("./dynamic_filter").attrib.get("default_value"), "Starter")
        self.assertTrue(all(q.attrib["group"] == "Starter" for q in qf_r.findall("./quests/quest")))

        # Ready quest (1001 Create Your Dynasty): state_id=3, clean XP+Stubs reward (display_index=6)
        q1001 = next(q for q in q_r.findall("./quests/quest") if q.attrib["mlb_quest_id"] == "1001")
        self.assertEqual(q1001.attrib["state_id"], "3")
        self.assertEqual(q1001.attrib["is_ready_index"], "1")
        self.assertEqual(q1001.attrib["current_progress"], "1")
        self.assertEqual(q1001.attrib["max_progress"], "1")
        self.assertEqual(q1001.attrib["display_progress"], "1/1")
        self.assertEqual(q1001.attrib.get("text_hx0t"), "Create DD Team")
        self.assertIn("Create your Diamond Dynasty team.", q1001.attrib.get("progress_lex7h", ""))
        r1001 = q1001.find("./reward")
        self.assertIsNotNone(r1001)
        self.assertEqual(r1001.attrib.get("display_index"), "6")
        self.assertEqual(r1001.attrib.get("xp"), "500")
        self.assertEqual(r1001.attrib.get("stubs"), "500")

        # In-progress quest (1002 First Victory): state_id=2, advance shows Advancement Report preview without claiming
        q1002 = next(q for q in q_r.findall("./quests/quest") if q.attrib["mlb_quest_id"] == "1002")
        self.assertEqual(q1002.attrib["state_id"], "2")
        prev_adv, _ = self._call_xml("/mlb_quest.advance", params={"mlb_quest_id": 1002})
        prev_el = prev_adv.find("./advancement_results")
        self.assertEqual(prev_el.attrib.get("state_id"), "3")
        self.assertEqual(prev_el.attrib.get("is_ready_index"), "0")
        self.assertGreaterEqual(len(prev_el.findall("./advancement_result")), 1)
        self.assertFalse(bool(self.state.profile.data["missions"]["1002"].get("claimed")))

        # Card-reward quest (2001 Five-Win Streak): display_index=7 with real roster card
        q2001 = next(q for q in q_r.findall("./quests/quest") if q.attrib["mlb_quest_id"] == "2001")
        r2001 = q2001.find("./reward")
        self.assertIsNotNone(r2001)
        self.assertEqual(r2001.attrib.get("display_index"), "7")
        self.assertGreater(int(r2001.attrib.get("roster_player_id", "0")), 0)
        self.assertGreater(int(r2001.attrib.get("actionshot_id", "0")), 0)

        # Direct mlb_quest.advance on ready mission 1001 redeems it and awards profile XP
        adv_r, _ = self._call_xml("/mlb_quest.advance", params={"mlb_quest_id": 1001})
        self.assertEqual(adv_r.find("./advancement_results").attrib["status"], "ok")
        self.assertEqual(adv_r.find("./advancement_results").attrib["state_id"], "4")
        adv_up = adv_r.find("./universal_profile")
        self.assertIsNotNone(adv_up)
        self.assertGreaterEqual(int(adv_up.attrib.get("xp", "0")), 500)
        self.assertEqual(int(adv_up.attrib.get("currency", "-1")), int(self.state.profile.stubs))
        self.assertEqual(int(adv_up.attrib.get("faction_tickets", "-1")), int(self.state.profile.tickets))
        up2_r, _ = self._call_xml("/universal_profile.view")
        self.assertGreaterEqual(int(up2_r.find("./universal_profile").attrib.get("xp", "0")), 500)

        # Double-redeem via mlb_quest.complete must return status_id=-1
        st_dup, _h_dup, body_dup = _http_req(
            self.base,
            "/mlb_quest.complete",
            method="POST",
            params={"mlb_quest_id": 1001},
        )
        self.assertEqual(st_dup, 200)
        self.assertEqual(ET.fromstring(body_dup).findtext("./status/id"), "-1")

        # Redeem ready mission 3001 (or force 1003 ready) via mlb_quest.complete
        self.state.profile.data["packs_opened"] = max(1, int(self.state.profile.data.get("packs_opened", 0)))
        self.state.profile.save()
        comp_r, _ = self._call_xml("/mlb_quest.complete", params={"mlb_quest_id": 1003})
        self.assertEqual(comp_r.find("./advancement_results").attrib["status"], "ok")
        self.assertEqual(comp_r.find("./advancement_results").attrib["state_id"], "4")
        comp_up = comp_r.find("./universal_profile")
        self.assertIsNotNone(comp_up)
        self.assertEqual(int(comp_up.attrib.get("currency", "-1")), int(self.state.profile.stubs))
        self.assertEqual(int(comp_up.attrib.get("faction_tickets", "-1")), int(self.state.profile.tickets))
        self.assertGreaterEqual(int(comp_up.attrib.get("faction_1_xp", "0")), 500)
        q_after, _ = self._call_xml("/mlb_quest.view")
        q1003_after = next(q for q in q_after.findall("./quests/quest") if q.attrib["mlb_quest_id"] == "1003")
        self.assertEqual(q1003_after.attrib["state_id"], "4")
        self.assertEqual(q1003_after.attrib["is_complete"], "true")

        # Cumulative XP & official EBOOT (0x01136104) leveling curve checks
        from dd_mlb16 import _xp_level_stats
        self.assertEqual(_xp_level_stats(0), (0, 0, 0, 500))
        self.assertEqual(_xp_level_stats(500), (1, 0, 0, 2000))
        self.assertEqual(_xp_level_stats(1500), (1, 50, 1000, 2000))
        self.assertEqual(_xp_level_stats(2500), (2, 0, 0, 2000))
        self.assertEqual(_xp_level_stats(1376107), (50, 100, 0, 0))

        # Active captain during 1001 (+500 XP) was Captain 2 (faction_1)
        up3_r, _ = self._call_xml("/universal_profile.view")
        up3 = up3_r.find("./universal_profile")
        self.assertGreaterEqual(int(up3.attrib["faction_1_xp"]), 500)
        self.assertGreaterEqual(int(up3.attrib["faction_1_level"]), 1)

        # Verify Captain 1 at 1500 XP -> Level 1, 50%; at 2500 XP -> Level 2, 0%; global level = sum
        cap1_ref = self.state.profile.data["factions"]["captains"]["1"]
        cap1_ref["xp"] = 1500
        self.state.profile.save()
        up4 = self._call_xml("/universal_profile.view")[0].find("./universal_profile")
        self.assertEqual(up4.attrib["faction_0_xp"], "1500")
        self.assertEqual(up4.attrib["client_faction_0_xp"], "1500")
        self.assertEqual(up4.attrib["faction_0_level"], "1")
        self.assertEqual(up4.attrib["faction_0_level_prog"], "50")
        self.assertEqual(up4.attrib["faction_0_cur_level_xp"], "1000")
        self.assertEqual(up4.attrib["faction_0_next_level_xp"], "2000")
        expected_sum = sum(int(up4.attrib[f"faction_{i}_level"]) for i in range(6))
        self.assertEqual(int(up4.attrib["level"]), expected_sum)

        cap1_ref["xp"] = 2500
        self.state.profile.save()
        up5 = self._call_xml("/universal_profile.view")[0].find("./universal_profile")
        self.assertEqual(up5.attrib["faction_0_xp"], "2500")
        self.assertEqual(up5.attrib["faction_0_level"], "2")
        self.assertEqual(up5.attrib["faction_0_level_prog"], "0")
        expected_sum2 = sum(int(up5.attrib[f"faction_{i}_level"]) for i in range(6))
        self.assertEqual(int(up5.attrib["level"]), expected_sum2)
        cap1_ref["xp"] = 0
        self.state.profile.save()

        # Conquest (387-hex BCUS01089 protocol + legacy migration)
        import dd_mlb16
        # Verify legacy 34-territory profile migrates cleanly on view
        self.state.profile.data["conquest"] = {
            "turn": 1,
            "phase": "reinforce",
            "reinforcements": 5,
            "territories": [{"id": 1, "hex_id": 1, "owner_id": 0, "fans": 12, "is_stronghold": True}],
        }
        self.state.profile.save()
        cq_r, _ = self._call_xml("/arena_quests.view")
        cq_q = cq_r.find("./quests/quest")
        self.assertIsNotNone(cq_q)
        self.assertEqual(cq_q.attrib["phase"], "0")
        self.assertEqual(cq_q.attrib["turn"], "1")
        self.assertEqual(cq_q.attrib["ter_benlx"], "1")
        self.assertEqual(cq_q.attrib["fan_aalll"], "10")
        self.assertEqual(cq_r.find("./quests/container").attrib["empty"], "1")
        self.assertEqual(len(cq_r.findall("./quests/teams/team")), 31)
        bits = [int(x) for x in cq_q.attrib["bits"].split(",")]
        self.assertEqual(len(bits), 387)
        user_hids = [i for i, v in enumerate(bits) if ((v >> 14) & 0x3F) == 30]
        self.assertEqual(len(user_hids), 1)
        uhid = user_hids[0]
        self.assertEqual((bits[uhid] >> 20) & 1, 1)
        self.assertEqual((bits[uhid] >> 7) & 0x7F, 10)
        mlb_caps = [i for i, v in enumerate(bits) if ((v >> 20) & 1) == 1 and ((v >> 14) & 0x3F) < 30]
        self.assertEqual(len(mlb_caps), 30)
        self.assertEqual(len({(bits[i] >> 14) & 0x3F for i in mlb_caps}), 30)

        # Attack empty neighbor
        empty_nb = next(nb for nb in dd_mlb16._CONQUEST_NEIGHBORS[uhid] if ((bits[nb] >> 14) & 0x3F) == 63)
        cq_atk, _ = self._call_xml("/arena_quests.attack_empty", params={"hex_id_from": uhid, "hex_id_to": empty_nb})
        self.assertEqual(cq_atk.tag, "response")
        self.assertIsNotNone(cq_atk.find("./stories"))
        cq_after_atk, _ = self._call_xml("/arena_quests.view")
        cq_after_atk_q = cq_after_atk.find("./quests/quest")
        self.assertEqual(cq_after_atk_q.attrib["ter_benlx"], "2")
        self.assertEqual(cq_after_atk_q.attrib["fan_aalll"], "10")
        bits2 = [int(x) for x in cq_after_atk_q.attrib["bits"].split(",")]
        self.assertEqual((bits2[empty_nb] >> 14) & 0x3F, 30)
        self.assertEqual((bits2[empty_nb] >> 7) & 0x7F, 9)
        self.assertEqual((bits2[uhid] >> 7) & 0x7F, 1)

        # Connected capital & territory BFS
        cap_conn_r, _ = self._call_xml("/arena_quests.get_connected_capital")
        cap_ids = {int(e.attrib["id"]) for e in cap_conn_r.findall("./connected/con")}
        self.assertEqual(cap_ids, {uhid, empty_nb})
        terr_conn_r, _ = self._call_xml("/arena_quests.get_connected_terr", params={"terr_id": empty_nb})
        terr_ids = {int(e.attrib["id"]) for e in terr_conn_r.findall("./connected/con")}
        self.assertEqual(terr_ids, {uhid})

        # Challenge team view & steal fans view
        chal_r, _ = self._call_xml("/arena_quests.challenge_team_view", params={"terr_id_from": empty_nb, "terr_id_to": mlb_caps[0]})
        chal_el = chal_r.find("./challenge")
        self.assertTrue(bool(chal_el.attrib.get("win_chance_desc")))
        self.assertGreaterEqual(int(chal_el.attrib["bar_pos"]), 1)
        self.assertLessEqual(int(chal_el.attrib["bar_pos"]), 10)
        skills = chal_r.findall("./challenge/skill_level")
        self.assertEqual(len(skills), 5)
        self.assertIn(skills[0].attrib["locked"], ("0", "1"))
        steal_r, _ = self._call_xml("/arena_quests.steal_fans_view")
        steal_teams = steal_r.findall("./steal_fans/teams/team")
        self.assertEqual(len(steal_teams), 30)
        self.assertGreater(int(steal_teams[0].attrib["aux"]), 0)
        self.assertEqual(len(steal_teams[0].findall("./skill")), 5)
        self.assertEqual(
            [s.attrib["skill_name"] for s in steal_teams[0].findall("./skill")],
            ["Rookie", "Veteran", "All-Star", "Hall of Fame", "Legend"],
        )

        # Sim conquest victory using explicit attacker/defender remaining counts
        enemy_hid = mlb_caps[0]
        cq_sim, _ = self._call_xml(
            "/arena_quests.sim",
            params={"attacker_id": empty_nb, "defender_id": enemy_hid, "attacker_score": 5, "defender_score": 0},
        )
        self.assertIsNotNone(cq_sim.find("./stories"))
        cq_after_sim, _ = self._call_xml("/arena_quests.view")
        bits3 = [int(x) for x in cq_after_sim.find("./quests/quest").attrib["bits"].split(",")]
        self.assertEqual((bits3[enemy_hid] >> 14) & 0x3F, 30)
        self.assertEqual((bits3[enemy_hid] >> 7) & 0x7F, 5)
        self.assertEqual((bits3[empty_nb] >> 7) & 0x7F, 1)

        # Skip phases: 0 -> 3 -> 4 (computes reinforcements) -> 5 -> 0 (increments turn + AI stories)
        self._call_xml("/arena_quests.skip_phase")  # 0 -> 3
        self.assertEqual(self._call_xml("/arena_quests.view")[0].find("./quests/quest").attrib["phase"], "3")
        self._call_xml("/arena_quests.skip_phase")  # 3 -> 4
        q4 = self._call_xml("/arena_quests.view")[0].find("./quests/quest")
        self.assertEqual(q4.attrib["phase"], "4")
        reinf_avail = int(q4.attrib["reinforcements"])
        self.assertGreaterEqual(reinf_avail, 3)

        # Reinforce & move
        self._call_xml("/arena_quests.reinforce", params={"terr_id": uhid, "amount": 2})
        q_reinf = self._call_xml("/arena_quests.view")[0].find("./quests/quest")
        bits_reinf = [int(x) for x in q_reinf.attrib["bits"].split(",")]
        self.assertEqual((bits_reinf[uhid] >> 7) & 0x7F, 3)
        self.assertEqual(int(q_reinf.attrib["reinforcements"]), reinf_avail - 2)
        self._call_xml("/arena_quests.reinforce", params={"terr_id": uhid, "amount": reinf_avail})  # auto -> phase 5
        q_move_phase = self._call_xml("/arena_quests.view")[0].find("./quests/quest")
        self.assertEqual(q_move_phase.attrib["phase"], "5")
        self._call_xml("/arena_quests.move", params={"terr_from_id": uhid, "terr_to_id": empty_nb, "amount": 2})
        bits_move = [int(x) for x in self._call_xml("/arena_quests.view")[0].find("./quests/quest").attrib["bits"].split(",")]
        self.assertEqual((bits_move[uhid] >> 7) & 0x7F, 1 + reinf_avail - 2)
        self.assertEqual((bits_move[empty_nb] >> 7) & 0x7F, 3)

        ai_r, _ = self._call_xml("/arena_quests.skip_phase")  # 5 -> 0 + turn 2 + AI expansion
        self.assertIsNotNone(ai_r.find("./stories"))
        self.assertGreater(len(ai_r.findall("./stories/story")), 0)
        q_t2 = self._call_xml("/arena_quests.view")[0].find("./quests/quest")
        self.assertEqual(q_t2.attrib["phase"], "0")
        self.assertEqual(q_t2.attrib["turn"], "2")

        # Battle Royale / Gauntlet
        self._call_xml("/arena_squad.delete_gauntlet")
        init_lu, _ = self._call_xml("/arena_squad.view_lineup", params={"squad_type": "gaunt"})
        self.assertEqual(init_lu.find("./arena_lineups").attrib["draft_state"], "-1")
        price_r, _ = self._call_xml("/arena_gauntlet.get_gauntlet_price")
        self.assertEqual(price_r.find("./gauntlet_price").attrib["price"], "1500")
        pay_r, _ = self._call_xml("/arena_gauntlet.pay_gauntlet")
        self.assertEqual(pay_r.find("./gauntlet").attrib["success"], "true")
        self.assertEqual(pay_r.find("./gauntlet").attrib["draft_state"], "0")
        picks_r, _ = self._call_xml("/arena_squad.view_picks")
        self.assertEqual(picks_r.find("./draft_state").attrib["draft_round"], "1")
        self.assertEqual(picks_r.find("./eabezmx").attrib["pdbd1zxz"], "0")
        self.assertEqual(picks_r.find("./eabezmx").attrib["diamond"], "2")
        self.assertEqual(picks_r.find("./eabezmx").attrib["gold"], "3")
        self.assertEqual(picks_r.find("./eabezmx").attrib["silver"], "7")
        self.assertEqual(picks_r.find("./eabezmx").attrib["bronze"], "8")
        self.assertEqual(picks_r.find("./eabezmx").attrib["common"], "5")
        picks = picks_r.findall("./arena_cards/arena_card")
        if picks:
            self.assertTrue(int(picks[0].attrib.get("actionshot_id", "0")) > 0)
            self.assertTrue(bool(picks[0].attrib.get("actionshot_handle", "")))
            for pk in picks:
                pos_int = int(pk.attrib["position"])
                role_int = int(pk.attrib["role"])
                self.assertGreaterEqual(pos_int, 0)
                self.assertLessEqual(pos_int, 8)
                self.assertIn(role_int, (-1, 0, 1, 2))
                if pos_int == 0:
                    self.assertGreaterEqual(role_int, 0)
                else:
                    self.assertEqual(role_int, -1)
            p_r, _ = self._call_xml("/arena_squad.pick_card", params={"item_mlb_player_id": picks[0].attrib["id"]})
            self.assertEqual(p_r.find("./arena_cards").attrib["draft_state"], "1")
            self.assertEqual(p_r.find("./draft_state").attrib["draft_round"], "2")
            self.assertEqual(p_r.find("./eabezmx").attrib["pdbd1zxz"], "0")
            self.assertEqual(p_r.find("./eabezmx").attrib["diamond"], "1")
            lu_r, _ = self._call_xml("/arena_squad.view_lineup", params={"squad_type": "gaunt"})
            self.assertEqual(lu_r.find("./arena_lineups").attrib["rank"], "0")
            lineup_nodes = lu_r.findall("./arena_lineups/lineup/position")
            self.assertEqual(len(lineup_nodes), 8)
            self.assertTrue(any(n.attrib.get("id") == "-2" for n in lineup_nodes))
            real_pos = [
                n for n in (
                    lineup_nodes
                    + lu_r.findall("./arena_lineups/bench/position")
                    + lu_r.findall("./arena_lineups/starters/position")
                    + lu_r.findall("./arena_lineups/relief/position")
                )
                if n.attrib.get("id") != "-2"
            ]
            self.assertEqual(len(real_pos), 1)
            # Complete remaining 24 rounds and verify balanced 25-man roster (5 SP / 7 RP / 8 lineup / 5 bench)
            cur_picks = p_r.findall("./arena_cards/arena_card")
            for _ in range(24):
                self.assertTrue(cur_picks)
                nxt_r, _ = self._call_xml("/arena_squad.pick_card", params={"item_mlb_player_id": cur_picks[0].attrib["id"]})
                cur_picks = nxt_r.findall("./arena_cards/arena_card")
            full_lu, _ = self._call_xml("/arena_squad.view_lineup", params={"squad_type": "gaunt"})
            self.assertEqual(full_lu.find("./arena_lineups").attrib["draft_state"], "25")
            starters = full_lu.findall("./arena_lineups/starters/position")
            relief = full_lu.findall("./arena_lineups/relief/position")
            lineup = full_lu.findall("./arena_lineups/lineup/position")
            bench = full_lu.findall("./arena_lineups/bench/position")
            self.assertEqual(len(starters), 5)
            self.assertEqual(len(relief), 7)
            self.assertEqual(len(lineup), 8)
            self.assertEqual(len(bench), 5)
            self.assertFalse(any(n.attrib.get("id") == "-2" for n in lineup))
            self.assertTrue(all(n.attrib.get("display_position") == "SP" for n in starters))
            self.assertTrue(all(n.attrib.get("display_position") in ("RP", "CP") for n in relief))
        rew_r, _ = self._call_xml("/arena_squad.view_rewards")
        self.assertIsNotNone(rew_r.find("./rewards"))
        up_el = rew_r.find("./upcoming")
        self.assertIsNotNone(up_el)
        if picks:
            for attr in ("first_name", "last_name", "ovr", "actionshot_handle", "actionshot_id", "mlb_team_color"):
                self.assertTrue(bool(up_el.attrib.get(attr)), f"Missing {attr} on <upcoming>")
        self.assertEqual(rew_r.find("./over").attrib["over"], "0")
        del_r, _ = self._call_xml("/arena_squad.delete_gauntlet")
        self.assertEqual(del_r.find("./gauntlet").attrib["draft_state"], "-1")

        # Unified mlb_game.* + deserter + Captain mission progress & rollover reward
        # Switch to Captain 1 (Clutch Hitters) and ensure at least one starting lineup card qualifies
        self._call_xml("/faction.view", params={"faction_id": 1})
        lineup0 = self.state.profile.data["squad"]["lineup"][0]
        self.state.profile.data["inventory"][str(lineup0)]["batting_clutch"] = 80
        cap1 = self.state.profile.data["factions"]["captains"]["1"]
        cap1["mission_progress"] = 0
        cap1["mission_completed"] = 0
        self.state.profile.save()
        tickets_before_g1 = int(self.state.profile.tickets)
        g_r, _ = self._call_xml("/mlb_game.create", params={"is_complete": 1, "my_runs": 5, "opp_runs": 2, "my_hits": 9, "opp_hits": 4, "game_is_ai": 1})
        gid = g_r.find("./mlb_game").attrib["mlb_game_id"]
        st1_r, _ = self._call_xml("/faction.view_store", params={"faction_id": 1})
        m1 = st1_r.find("./faction/mission")
        self.assertGreater(int(m1.attrib["progress"]), 0)
        # Seed progress near 100 so next completed game rolls over and awards +25 bonus tickets
        cap1["mission_progress"] = 95
        completed_before_g2 = int(cap1["mission_completed"])
        self.state.profile.save()
        tickets_before_g2 = int(self.state.profile.tickets)
        self._call_xml("/mlb_game.create", params={"is_complete": 1, "my_runs": 3, "opp_runs": 1, "my_hits": 7, "opp_hits": 3, "game_is_ai": 1})
        st2_r, _ = self._call_xml("/faction.view_store", params={"faction_id": 1})
        m2 = st2_r.find("./faction/mission")
        delta_completed = int(m2.attrib["completed"]) - completed_before_g2
        self.assertGreaterEqual(delta_completed, 1)
        self.assertEqual(m2.attrib["total_achived"], m2.attrib["completed"])
        # Win gives +30 game tickets plus +25 per mission completion
        self.assertEqual(int(self.state.profile.tickets), tickets_before_g2 + 30 + 25 * delta_completed)
        # Make sure first game also granted at least win tickets
        self.assertGreaterEqual(tickets_before_g2, tickets_before_g1 + 30)
        gv_r, _ = self._call_xml("/mlb_game.view")
        gv_games = gv_r.find("./games")
        self.assertGreaterEqual(int(gv_games.attrib["count"]), 1)
        self.assertTrue(gv_games.attrib.get("dynamic_filters"))
        self.assertTrue(gv_games.attrib.get("dynamic_filters_default"))
        first_game = gv_games.find("./game")
        self.assertIsNotNone(first_game)
        self.assertEqual(first_game.attrib.get("game_mode"), "ARENA")
        self.assertTrue(first_game.attrib.get("game_uuid"))
        self.assertTrue(first_game.attrib.get("aaaaaaadyjjy"))
        gd_r, _ = self._call_xml("/mlb_game.view_details", params={"mlb_game_id": gid})
        self.assertIsNotNone(gd_r.find("./game"))
        self.assertEqual(gd_r.find("./game").attrib["home_score"], "5")
        self.assertTrue(gd_r.find("./game").attrib.get("game_log"))
        self.assertEqual(len(gd_r.findall("./game/box_score/team")), 2)
        pcr_r, _ = self._call_xml("/player_complaint.reasons")
        pcr_nodes = pcr_r.findall("./player_complaint_reasons/player_complaint_reason")
        self.assertGreater(len(pcr_nodes), 0)
        self.assertTrue(pcr_nodes[0].attrib.get("name"))
        pcc_r, _ = self._call_xml("/player_complaint.create")
        self.assertIsNotNone(pcc_r.find("./player_complaint"))
        self._call_xml("/player.deserter_check")

    def test_squad_assign_and_swap(self):
        self._call_xml("/arena_team.create", params={"name": "Sluggers", "location": "Austin"})
        lineup = list(self.state.profile.data["squad"]["lineup"])
        bench = list(self.state.profile.data["squad"]["bench"])
        inv_ids = [int(k) for k in self.state.profile.data["inventory"].keys()]
        cid = next(i for i in inv_ids if i not in lineup)

        assign_r, _ = self._call_xml(
            "/arena_squads/assign_player.xml",
            params={"item_mlb_player_id": cid, "slot": 0, "type": "lineup"},
        )
        slot0 = assign_r.find("./arena_lineups/lineup/position[@slot='0']")
        self.assertIsNotNone(slot0)
        self.assertEqual(slot0.attrib["id"], str(cid))
        self.assertEqual(self.state.profile.data["squad"]["lineup"][0], cid)

        lineup_after = list(self.state.profile.data["squad"]["lineup"])
        bench_after = list(self.state.profile.data["squad"]["bench"])
        l0, b0 = lineup_after[0], bench_after[0]
        swap_r, _ = self._call_xml(
            "/arena_squads/swap_player.xml",
            params={"type1": "lineup", "type2": "bench", "slot_from": 0, "slot_to": 0},
        )
        self.assertEqual(swap_r.find("./arena_lineups/lineup/position[@slot='0']").attrib["id"], str(b0))
        self.assertEqual(swap_r.find("./arena_lineups/bench/position[@slot='0']").attrib["id"], str(l0))
        self.assertEqual(self.state.profile.data["squad"]["lineup"][0], b0)
        self.assertEqual(self.state.profile.data["squad"]["bench"][0], l0)

        # Cross-group DD player move (starters -> lineup) must backfill vacated Rotation slot with a pitcher
        self._call_xml("/arena_player.create_dd_player", params={"first_name": "TwoWay", "last_name": "Star", "position": "SS"})
        dd_id = int(self.state.profile.data["dd_player"]["id"])
        self._call_xml(
            "/arena_squads/assign_player.xml",
            params={"item_mlb_player_id": dd_id, "slot": 0, "type": "starters"},
        )
        self.assertEqual(self.state.profile.data["squad"]["starters"][0], dd_id)
        displaced_id = int(self.state.profile.data["squad"]["lineup"][4])
        self._call_xml(
            "/arena_squads/assign_player.xml",
            params={"item_mlb_player_id": dd_id, "slot": 4, "type": "lineup"},
        )
        self.assertEqual(self.state.profile.data["squad"]["lineup"][4], dd_id)
        new_sp0 = int(self.state.profile.data["squad"]["starters"][0])
        self.assertNotEqual(new_sp0, displaced_id)
        sp0_card = self.state.profile.data["inventory"][str(new_sp0)]
        self.assertTrue(bool(sp0_card.get("is_pitcher")))

    def test_hotbar_select_routes(self):
        # Empty usernames: must still return <players> (never singular <player count="0"/>)
        bl_empty, _ = self._call_xml("/players/batch_lookup.xml", method="POST", params={"usernames": ""})
        players_el = bl_empty.find("./players")
        self.assertIsNotNone(players_el)
        self.assertIsNone(bl_empty.find("./player"))
        self.assertEqual(len(players_el.findall("./player")), 0)

        # Matching local username: returns <players><player .../></players>
        bl_match, _ = self._call_xml(
            "/players/batch_lookup.xml",
            method="POST",
            params={"usernames": f"other_user, {self.state.profile.username}"},
        )
        players_match = bl_match.find("./players")
        self.assertIsNotNone(players_match)
        found = players_match.findall("./player")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].attrib["username"], self.state.profile.username)
        self.assertEqual(found[0].attrib["presence"], "ONLINE")
        self.assertEqual(found[0].attrib["skill_level_name"], "All-Star")
        self.assertEqual(found[0].attrib["id"], str(self.state.profile.player_id))

        # Direct dotted challenge/batch lookup routes must also return <players>
        for route_path in ("/player.hotbar_lookup_for_challenge", "/player.batch_lookup_for_challenge"):
            r, _ = self._call_xml(route_path, method="POST", params={"usernames": ""})
            self.assertIsNotNone(r.find("./players"), f"Missing <players> for {route_path}")
            self.assertIsNone(r.find("./player"), f"Unexpected root <player> for {route_path}")

        # player.info must expose elo
        info_r, _ = self._call_xml("/players/info2.xml", method="GET")
        player_el = info_r.find("./player")
        self.assertIsNotNone(player_el)
        self.assertIn("elo", player_el.attrib)

        # live_games.hotbar (via /live_games/ticker.xml) must return <games date="...">
        lg_r, _ = self._call_xml("/live_games/ticker.xml", method="GET")
        games_el = lg_r.find("./games")
        self.assertIsNotNone(games_el)
        self.assertTrue(bool(games_el.attrib.get("date")))

        # RSS headline routes
        rss_top, _ = self._call_xml("/rss_items/top_headlines.xml", method="GET")
        self.assertIsNotNone(rss_top.find("./rss_providers"))
        rss_prov, _ = self._call_xml("/rss_items/top_headlines_by_provider.xml", method="GET")
        self.assertIsNotNone(rss_prov.find("./rss_provider"))
        self.assertIsNotNone(rss_prov.find("./rss_items"))

    def test_arena_team_view_required_mlb16_player_attrs(self):
        required_profile_attrs = (
            "first_name", "last_name", "age", "birthplace", "weight", "height",
            "skin_tone", "position", "role", "service_years", "throw_hand", "bat_hand",
            "secondary_pos_c", "secondary_pos_1b", "secondary_pos_2b", "secondary_pos_3b",
            "secondary_pos_ss", "secondary_pos_lf", "secondary_pos_cf", "secondary_pos_rf",
            "has_actionshot", "i_am_legend", "jersey_number", "original_jersey_number",
            "roster_player_id", "first_name_id", "last_name_id",
            "anim_walkup", "anim_take_pitch_strike", "anim_practice_swing", "anim_stride",
            "anim_take_pitch", "anim_miss", "anim_homerun_left", "anim_homerun_right",
            "anim_follow_through",
        )
        self._call_xml("/arena_team.create", params={"name": "Sluggers", "location": "Austin"})

        for path, params in (
            ("/arena_team.view", None),
            ("/arena_team.view_by_team", {"team_id": 0}),
        ):
            r, _ = self._call_xml(path, params=params)
            players = r.findall("./arena_players/arena_player")
            self.assertGreaterEqual(len(players), 25, f"Too few players on {path}")

            starters = [
                p for p in players
                if p.attrib.get("is_active") == "true"
                and p.attrib.get("pitching_role") == "1"
            ]
            self.assertEqual(len(starters), 5, f"Expected 5 active SP on {path}")
            self.assertEqual(
                sorted(p.attrib.get("pitching_position") for p in starters),
                ["0", "1", "2", "3", "4"],
            )

            for p in players:
                self.assertEqual(p.attrib.get("item_id"), p.attrib.get("id"))
                self.assertIn("rarity_id", p.attrib)
                self.assertIn("card_year", p.attrib)
                self.assertIn("matchup_rating", p.attrib)
                self.assertIn("stars", p.attrib)
                self.assertIn("ethnicity", p.attrib)
                self.assertIn("mlb_service_years", p.attrib)
                self.assertIn("mlb_service_days", p.attrib)
                if p.attrib.get("has_actionshot") == "true":
                    self.assertTrue(bool(p.attrib.get("actionshot_handle", "")))
                    self.assertGreater(int(p.attrib.get("actionshot_id", "0")), 0)
                for attr in required_profile_attrs:
                    self.assertIn(attr, p.attrib, f"Missing {attr} on {path} player {p.attrib.get('id')}")

        # DD Created Player (id="99001", roster_player_id="-1") must omit item_id so CDataArena defaults to -1
        self._call_xml("/arena_player.create_dd_player", params={"first_name": "Ace", "last_name": "Custom", "position": "SP"})
        r_dd, _ = self._call_xml("/arena_team.view")
        dd_players = [
            p for p in r_dd.findall("./arena_players/arena_player")
            if p.attrib.get("roster_player_id") == "-1"
        ]
        self.assertEqual(len(dd_players), 1)
        self.assertEqual(dd_players[0].attrib.get("id"), "99001")
        self.assertNotIn("item_id", dd_players[0].attrib)
        for attr in required_profile_attrs:
            self.assertIn(attr, dd_players[0].attrib)

        # Round-trip arena_player.update_appearances including array fields, weight offset, birthplace, and jersey 0
        packed_u32 = [134217728, 12, 34, 0, 0, 0, 0, 0, 9]
        appear_vals = [50] * 134
        appear_vals[15] = 33
        acc_colors = [1] * 33
        beard_colors = [2, 3, 4, 5, 6]
        app_payload = json.dumps({
            "player": {
                "PACKED_U32": packed_u32,
                "APPEAR_VALUES": appear_vals,
                "CURR_SKIN_EFF": -1,
                "PIMPLES": 2,
                "ACCESSORY_COLORS": acc_colors,
                "SKIN_TONE": 8,
                "HAIR_COLOR": 4,
                "BROW_COLOR": 5,
                "BEARD_COLORS": beard_colors,
            }
        })
        self._call_xml("/arena_player.update_appearances", params={
            "first_name": "Kelvin",
            "last_name": "Quida",
            "weight": "115",
            "height": "75",
            "birthplace": "42",
            "jersey_number": "0",
            "skin_tone": "8",
            "anim_walkup": "5",
            "pitch_type_1": "0",
            "pitch_type_2": "6",
            "arena_player_appearances": app_payload,
        })
        r_dd2, _ = self._call_xml("/arena_team.view")
        ap_container = r_dd2.find("./arena_players")
        app_names = ap_container.attrib.get("appearance_names", "").split("|")
        for req_k in ("PACKED_U32", "APPEAR_VALUES", "ACCESSORY_COLORS", "BEARD_COLORS"):
            self.assertIn(req_k, app_names)
        dd_p2 = next(
            p for p in ap_container.findall("./arena_player")
            if p.attrib.get("roster_player_id") == "-1"
        )
        self.assertEqual(dd_p2.attrib.get("weight"), "115")
        self.assertEqual(dd_p2.attrib.get("height"), "75")
        self.assertEqual(dd_p2.attrib.get("birthplace"), "42")
        self.assertEqual(dd_p2.attrib.get("jersey_number"), "0")
        self.assertEqual(dd_p2.attrib.get("skin_tone"), "8")
        self.assertEqual(dd_p2.attrib.get("anim_walkup"), "5")
        app_vals_out = dd_p2.attrib.get("player_appearances", "").split("|")
        self.assertEqual(len(app_vals_out), len(app_names))
        app_map = dict(zip(app_names, app_vals_out))
        self.assertEqual(app_map["PACKED_U32"], ",".join(str(x) for x in packed_u32))
        self.assertEqual(app_map["APPEAR_VALUES"], ",".join(str(x) for x in appear_vals))
        self.assertEqual(app_map["ACCESSORY_COLORS"], ",".join(str(x) for x in acc_colors))
        self.assertEqual(app_map["BEARD_COLORS"], ",".join(str(x) for x in beard_colors))

    def test_arena_player_view_by_item_mlb_player_id(self):
        required_attrs = (
            "roster_player_id",
            "first_name",
            "last_name",
            "has_actionshot",
            "i_am_legend",
            "team_id",
            "jersey_number",
            "attribute_names",
            "player_attributes",
        )
        self._call_xml("/arena_team.create", params={"name": "Sluggers", "location": "Austin"})
        r_team, _ = self._call_xml("/arena_team.view")
        players = r_team.findall("./arena_players/arena_player")
        self.assertGreater(len(players), 0)
        target_id = players[0].attrib["id"]

        r_view, _ = self._call_xml(
            "/arena_players/view.xml",
            params={"item_mlb_player_id": target_id},
        )
        ap = r_view.find("./arena_player")
        self.assertIsNotNone(ap)
        self.assertEqual(ap.attrib.get("id"), target_id)
        self.assertNotEqual(ap.attrib.get("id"), "0")
        for attr in required_attrs:
            self.assertIn(attr, ap.attrib, f"Missing {attr} on arena_player.view for {target_id}")

        r_missing, _ = self._call_xml(
            "/arena_players/view.xml",
            params={"item_mlb_player_id": 987654},
        )
        ap_missing = r_missing.find("./arena_player")
        self.assertIsNotNone(ap_missing)
        self.assertEqual(ap_missing.attrib.get("id"), "987654")
        for attr in required_attrs:
            self.assertIn(attr, ap_missing.attrib, f"Missing {attr} on fallback arena_player.view")

        # Sentinel negative ID (-1) for DD player must be echoed back as id="-1" to avoid cache-miss loops
        self._call_xml("/arena_player.create_dd_player", params={"first_name": "Cache", "last_name": "Test"})
        r_neg, _ = self._call_xml(
            "/arena_players/view.xml",
            params={"item_mlb_player_id": "-1"},
        )
        ap_neg = r_neg.find("./arena_player")
        self.assertIsNotNone(ap_neg)
        self.assertEqual(ap_neg.attrib.get("id"), "-1")

    def test_mlb16_game_quit_summary_history_and_rookie_rewards(self):
        self._call_xml("/arena_team.create", params={"name": "Sluggers", "location": "Austin"})
        pid = self.state.profile.player_id

        # 1-based MLB 16 engine skill_level resolution (0=Beginner -> Rookie, 1..5=Rookie..Legend)
        self.assertEqual(_resolve_skill_tier(0)["name"], "Rookie")
        self.assertEqual(_resolve_skill_tier(1)["name"], "Rookie")
        self.assertEqual(_resolve_skill_tier(1)["gold"], 2)
        self.assertEqual(_resolve_skill_tier(1)["diamond"], 0)
        self.assertEqual(_resolve_skill_tier(2)["name"], "Veteran")
        self.assertEqual(_resolve_skill_tier(3)["name"], "All-Star")
        self.assertEqual(_resolve_skill_tier(4)["name"], "Hall of Fame")
        self.assertEqual(_resolve_skill_tier(5)["name"], "Legend")
        self.assertEqual(_resolve_skill_tier(None)["name"], "Rookie")

        # 1) Local QUIT game (0 innings, 0-0, Rookie=1, vs Rays=3)
        inv_before = len(self.state.profile.data.get("inventory", {}))
        quit_gd = {
            "general": {
                "game_mode": "ARENA",
                "home_game_state": "QUIT",
                "away_game_state": "FINISHED",
                "home_player_id": pid,
                "away_player_id": 0,
                "home_mlb_team_id": pid,
                "away_mlb_team_id": 3,
                "is_ai_game": True,
                "is_complete": False,
                "game_uuid": "test-quit-uuid",
            },
            "game_stats": {
                "innings": 0,
                "home_team": {"b_runs": 0, "b_hits": 0, "f_errors": 0},
                "away_team": {"b_runs": 0, "b_hits": 0, "f_errors": 0},
            },
            "box_score": {
                "away_team": {"team_id": 3, "team_name": "Rays", "r": "0", "h": "0", "e": "0", "last_inning": 0},
                "home_team": {"team_id": pid, "team_name": "Sluggers", "r": "0", "h": "0", "e": "0", "last_inning": 0},
            },
            "cpu_team": 3,
            "home_team": pid,
            "away_team": 3,
            "skill_level": 1,
        }
        q_r, _ = self._call_xml(
            "/mlb_games/create.xml",
            params={
                "game_is_ai": 1,
                "game_state": "QUIT",
                "game_uuid": "test-quit-uuid",
                "game_data": json.dumps(quit_gd),
            },
        )
        mlb_g = q_r.find("./mlb_game")
        self.assertEqual(mlb_g.attrib["wins"], "0")
        self.assertEqual(mlb_g.attrib["losses"], "1")
        self.assertEqual(mlb_g.attrib["reward_stubs"], "0")
        saved_q = self.state.profile.data["games"][-1]
        self.assertIs(saved_q["won"], False)
        self.assertIs(saved_q["did_quit"], True)
        self.assertEqual(saved_q["skill_level"], 1)

        # Post Game Summary for quit game
        sum_r, _ = self._call_xml("/arena_games/summary.xml", method="GET", params={"uuid": "test-quit-uuid"})
        ags = sum_r.find("./arena_game_summary")
        self.assertIsNotNone(ags)
        self.assertEqual(ags.attrib["winning_team"], "Rays")
        ags_game = ags.find("./game")
        self.assertIsNotNone(ags_game)
        self.assertEqual(ags_game.attrib["innings"], "0")
        self.assertEqual(ags_game.attrib["home_runs"], "0")
        self.assertEqual(ags_game.attrib["away_runs"], "0")
        self.assertEqual(ags_game.attrib["inning_1"], "1")

        # create_picks must bail out (status_id=-1) on quit game without granting a card
        st_p, _h_p, body_p = _http_req(self.base, "/arena_players/create_picks.xml", method="GET")
        self.assertEqual(st_p, 200)
        root_p = ET.fromstring(body_p)
        self.assertEqual(root_p.findtext("./status/id"), "-1")
        self.assertEqual(len(self.state.profile.data.get("inventory", {})), inv_before)

        # Game History list for quit game
        hist_r, _ = self._call_xml(
            "/mlb_games/view.xml",
            method="GET",
            params={"game_mode": "ALL", "page": 1, "player_id": pid},
        )
        g_el = hist_r.find("./games/game")
        self.assertIsNotNone(g_el)
        self.assertTrue(g_el.attrib["display_date"] and g_el.attrib["display_date"] != "0")
        self.assertTrue(g_el.attrib["home_full_name"])
        self.assertTrue(g_el.attrib["away_full_name"])
        self.assertEqual(g_el.attrib["home_display_result"], "L")
        self.assertEqual(g_el.attrib["away_display_result"], "W")
        self.assertEqual(g_el.attrib["home_mlb_team_id"], str(pid))
        self.assertEqual(g_el.attrib["away_mlb_team_id"], "3")
        self.assertEqual(g_el.attrib["winning_mlb_team_id"], "3")
        self.assertEqual(g_el.attrib["game_uuid"], "test-quit-uuid")
        self.assertEqual(g_el.attrib["inning_1"], "1")

        # 2) Completed Rookie WIN (skill_level=1, 4-1 in 9 innings vs Orioles=0)
        win_gd = {
            "general": {
                "game_mode": "ARENA",
                "home_game_state": "FINISHED",
                "away_game_state": "FINISHED",
                "home_player_id": pid,
                "away_player_id": 0,
                "home_mlb_team_id": pid,
                "away_mlb_team_id": 0,
                "is_ai_game": True,
                "is_complete": True,
                "game_uuid": "test-win-uuid",
            },
            "game_stats": {
                "innings": 9,
                "home_team": {"b_runs": 4, "b_hits": 8, "f_errors": 0},
                "away_team": {"b_runs": 1, "b_hits": 4, "f_errors": 1},
            },
            "box_score": {
                "away_team": {"team_id": 0, "team_name": "Orioles", "r": "0,0,1,0,0,0,0,0,0", "h": "4", "e": "1", "last_inning": 9},
                "home_team": {"team_id": pid, "team_name": "Sluggers", "r": "1,0,2,0,0,1,0,0,0", "h": "8", "e": "0", "last_inning": 9},
            },
            "cpu_team": 0,
            "home_team": pid,
            "away_team": 0,
            "skill_level": 1,
        }
        w_r, _ = self._call_xml(
            "/mlb_games/create.xml",
            params={
                "game_is_ai": 1,
                "game_state": "FINISHED",
                "game_uuid": "test-win-uuid",
                "game_data": json.dumps(win_gd),
            },
        )
        self.assertEqual(w_r.find("./mlb_game").attrib["wins"], "1")
        w_sum, _ = self._call_xml("/arena_games/summary.xml", method="GET", params={"uuid": "test-win-uuid"})
        w_ags = w_sum.find("./arena_game_summary")
        self.assertEqual(w_ags.attrib["winning_team"], "Sluggers")
        self.assertEqual(w_ags.find("./game").attrib["innings"], "9")
        self.assertEqual(w_ags.find("./game").attrib["home_runs"], "4")
        self.assertEqual(w_ags.find("./game").attrib["away_runs"], "1")

        w_picks, _ = self._call_xml("/arena_players/create_picks.xml", method="GET")
        self.assertEqual(len(w_picks.findall("./arena_cards/arena_card")), 10)

        # Verify 200 seeded Rookie rolls produce strictly 0 Diamond cards
        roster = self.state.router.roster_players
        if roster:
            rng = random.Random(12345)
            rookie_tier = _resolve_skill_tier(1)
            diamonds = 0
            for _ in range(200):
                cards = _roll_weighted_postgame_cards(roster, rookie_tier, won=True, count=10, rng=rng)
                diamonds += sum(1 for c in cards if int(c.get("rarity_id", 0)) == 4)
            self.assertEqual(diamonds, 0)

        # 3) Completed Rookie LOSS still grants post-game award (reduced odds)
        loss_gd = json.loads(json.dumps(win_gd))
        loss_gd["general"]["game_uuid"] = "test-loss-uuid"
        loss_gd["game_stats"]["home_team"]["b_runs"] = 1
        loss_gd["game_stats"]["away_team"]["b_runs"] = 5
        l_r, _ = self._call_xml(
            "/mlb_games/create.xml",
            params={
                "game_is_ai": 1,
                "game_state": "FINISHED",
                "game_uuid": "test-loss-uuid",
                "game_data": json.dumps(loss_gd),
            },
        )
        self.assertEqual(l_r.find("./mlb_game").attrib["losses"], "2")
        l_picks, _ = self._call_xml("/arena_players/create_picks.xml", method="GET")
        self.assertEqual(len(l_picks.findall("./arena_cards/arena_card")), 10)

    def test_dd_player_feed_preview_and_confirm(self):
        self._call_xml("/arena_team.create", params={"name": "Sluggers", "location": "Austin"})
        self._call_xml("/arena_player.create_dd_player", params={"first_name": "Test", "last_name": "Slugger"})
        self._call_xml("/arena_player.update_appearances", params={
            "first_name": "Test",
            "last_name": "Slugger",
            "arena_player_appearances": json.dumps({"player": {"SKIN_TONE": 8, "HAIR_COLOR": 4}}),
        })
        # Verify DD player card in My Squad uses positive int16 actionshot_id=32767 so ActionGeneric.tx3 renders
        sq_inv_r, _ = self._call_xml("/arena_squad.view_inventory", params={"pos_filter": "C"})
        dd_card = next(
            (c for c in sq_inv_r.findall(".//arena_card") if c.attrib.get("id") == "99001" or c.attrib.get("is_dd_player") == "true"),
            None,
        )
        self.assertIsNotNone(dd_card)
        self.assertEqual(dd_card.attrib.get("actionshot_id"), "32767")

        # Verify Star (DD) tab emits nested arena_player, arena_player_ranks, and DPicon_Rarity hash tag
        dd_tab_r, _ = self._call_xml("/arena_squad.view_inventory", params={"pos_filter": "DD"})
        outer_ap = dd_tab_r.find("./arena_player")
        self.assertIsNotNone(outer_ap)
        self.assertEqual(outer_ap.attrib.get("id"), "99001")
        inner_ap = outer_ap.find("./arena_player")
        self.assertIsNotNone(inner_ap)
        self.assertEqual(inner_ap.attrib.get("first_name"), "Test")
        self.assertEqual(inner_ap.attrib.get("last_name"), "Slugger")
        def _ui_hash(s):
            hh = 0
            for ch in s.lower().encode("ascii"):
                hh = (((hh << 8) | (hh >> 24)) & 0xFFFFFFFF) ^ ch
            return hh | 0x80000000

        for alias, orig in (("pos_pos_1b", "1b"), ("pos_pos_2b", "2b"), ("pos_pos_3b", "3b")):
            self.assertEqual(_ui_hash(alias), _ui_hash(orig))

        pos_keys = ("c", "pos_pos_1b", "pos_pos_2b", "pos_pos_3b", "ss", "lf", "cf", "rf", "sp")
        ranks_el = dd_tab_r.find("./arena_player_ranks")
        self.assertIsNotNone(ranks_el)
        for pk in pos_keys:
            val = int(ranks_el.attrib.get(pk, "0"))
            self.assertGreaterEqual(val, 1)
            self.assertLessEqual(val, 99)
        rar_tag = "arena_player_ranks_badpcfx_"
        self.assertEqual(_ui_hash(rar_tag), 0x9F524961)
        rar_el = dd_tab_r.find(f"./{rar_tag}")
        self.assertIsNotNone(rar_el)
        for pk in pos_keys:
            rval = int(rar_el.attrib.get(pk, "-1"))
            self.assertGreaterEqual(rval, 0)
            self.assertLessEqual(rval, 4)

        # Verify DD player also appears in SP pitching tab
        sp_tab_r, _ = self._call_xml("/arena_squad.view_inventory", params={"pos_filter": "SP"})
        self.assertTrue(
            any(c.attrib.get("id") == "99001" for c in sp_tab_r.findall("./arena_cards/arena_card"))
        )
        # Grant a non-squad player card via daily login so feed_cards is non-empty
        self._call_xml("/mlb_login.check_daily")

        fc_r, _ = self._call_xml("/arena_player.feed_cards")
        cards = fc_r.findall("./arena_cards/arena_card")
        self.assertGreaterEqual(len(cards), 1)
        target_cid = cards[0].attrib.get("roster_id") or cards[0].attrib.get("id")
        self.assertIn(target_cid, self.state.profile.data["inventory"])
        qty_before = int(self.state.profile.data["inventory"][target_cid].get("quantity", 1))
        base_before = dict(self.state.profile.data["dd_player"]["base_attrs"])

        # Preview (display_only=true) must return full FEEDCARDS schema without mutating profile
        prev_r, _ = self._call_xml(
            "/arena_player.feed",
            params={"display_only": "true", "players": target_cid},
        )
        p_el = prev_r.find("./player")
        self.assertIsNotNone(p_el)
        self.assertEqual(p_el.attrib.get("first_name"), "Test")
        self.assertEqual(p_el.attrib.get("last_name"), "Slugger")
        dd_id_str = str(self.state.profile.data["dd_player"]["id"])
        self.assertGreater(int(p_el.attrib.get("roster_player_id", "0")), 0)
        self.assertEqual(p_el.attrib.get("roster_player_id"), dd_id_str)
        # Ensure ARENAMUG lookup via arena_player.view matches the emitted roster_player_id cache key
        v_r, _ = self._call_xml(
            "/arena_players/view.xml",
            params={"item_mlb_player_id": p_el.attrib["roster_player_id"]},
        )
        v_ap = v_r.find("./arena_player")
        self.assertIsNotNone(v_ap)
        self.assertEqual(v_ap.attrib.get("id"), p_el.attrib["roster_player_id"])
        self.assertTrue(bool(v_ap.attrib.get("appearance_names")))
        s_el = prev_r.find("./stats")
        self.assertIsNotNone(s_el)
        self.assertTrue(bool(s_el.attrib.get("best_pos")))
        for k in ("pos_rank_before", "pos_rank_after", "pitch_rank_before", "pitch_rank_after"):
            self.assertGreater(int(s_el.attrib.get(k, "0")), 0)
        pages = prev_r.findall("./pages/page")
        self.assertEqual(
            [pg.attrib.get("name") for pg in pages],
            ["HITTING", "OFFENSE", "FIELDING", "PITCHING", "PITCHING 2"],
        )
        all_attribs = prev_r.findall("./pages/page/attrib")
        self.assertGreater(len(all_attribs), 20)
        for ab in all_attribs:
            self.assertTrue(bool(ab.attrib.get("name")))
            self.assertEqual(ab.attrib.get("prog_total"), "99")
            self.assertIn("levels_up", ab.attrib)
            self.assertIn("attr", ab.attrib)
            self.assertIn("prog_old", ab.attrib)
            self.assertIn("prog_current", ab.attrib)
        # Ensure at least one attribute previews a positive gain
        self.assertTrue(any(ab.attrib.get("levels_up", "").startswith("+") for ab in all_attribs))
        # Inventory and DD player must remain untouched after preview
        self.assertIn(target_cid, self.state.profile.data["inventory"])
        self.assertEqual(int(self.state.profile.data["inventory"][target_cid].get("quantity", 1)), qty_before)
        self.assertEqual(self.state.profile.data["dd_player"]["base_attrs"], base_before)

        # Confirm (display_only=false) must consume the card and boost base_attrs
        conf_r, _ = self._call_xml(
            "/arena_player.feed",
            params={"display_only": "false", "players": target_cid},
        )
        self.assertIsNotNone(conf_r.find("./player"))
        self.assertIsNotNone(conf_r.find("./stats"))
        self.assertEqual(len(conf_r.findall("./pages/page")), 5)
        if qty_before > 1:
            self.assertEqual(int(self.state.profile.data["inventory"][target_cid].get("quantity", 1)), qty_before - 1)
        else:
            self.assertNotIn(target_cid, self.state.profile.data["inventory"])
        base_after = self.state.profile.data["dd_player"]["base_attrs"]
        self.assertTrue(any(int(base_after.get(k, 0)) > int(base_before.get(k, 0)) for k in base_before))

    def test_marketplace_ratings_and_listing_attrs(self):
        mv_r, _ = self._call_xml("/marketplaces/view.xml", params={"page": 1})
        items = mv_r.findall("./items/item")
        self.assertGreater(len(items), 0)
        first = items[0]
        # Every player item must carry raw rating attributes for the radar chart.
        for attr in ("stamina", "hits_per_bf", "k_per_bf", "bb_per_bf", "hr_per_bf", "contact_left", "fielding_ability"):
            self.assertIn(attr, first.attrib, f"Missing {attr} on marketplace.view item")
        lid = first.attrib["listing_id"]
        vl_r, _ = self._call_xml("/marketplaces/view_listing.xml", params={"listing_id": lid})
        mp = vl_r.find("./marketplace")
        self.assertIsNotNone(mp)
        self.assertEqual(mp.attrib.get("sales_tax"), "10")
        self.assertEqual(mp.attrib.get("display_sales_tax"), "10%")
        self.assertIn("owned", mp.attrib)
        self.assertIn("sellable", mp.attrib)
        its_sell = vl_r.find("./items_to_sell")
        its_buy = vl_r.find("./items_to_buy")
        self.assertTrue(its_sell.attrib.get("aaabaqj8d", "").startswith("BUY NOW:"))
        self.assertTrue(its_buy.attrib.get("arbaa_ciy", "").startswith("SELL NOW:"))

    def test_arena_player_stats_pitchers_and_hitters(self):
        # Seed distinct stats on two pitchers and two hitters so sorting & totals are verified.
        inv = self.state.profile.data["inventory"]
        pitchers = [c for c in inv.values() if isinstance(c, dict) and str(c.get("position", "")).upper() in ("P", "SP", "RP", "CP")]
        hitters = [c for c in inv.values() if isinstance(c, dict) and str(c.get("position", "")).upper() not in ("P", "SP", "RP", "CP")]
        self.assertGreaterEqual(len(pitchers), 2)
        self.assertGreaterEqual(len(hitters), 2)
        pitchers[0]["season_2015"] = {"g": 2, "w": 1, "l": 0, "sv": 0, "ip": 9.0, "p_k": 12, "p_bb": 2, "p_er": 1, "p_h": 5, "p_hr": 0}
        pitchers[1]["season_2015"] = {"g": 1, "w": 0, "l": 1, "sv": 0, "ip": 6.0, "p_k": 3, "p_bb": 4, "p_er": 3, "p_h": 7, "p_hr": 1}
        hitters[0]["season_2015"] = {"ab": 10, "h": 4, "r": 3, "rbi": 5, "hr": 2, "sb": 1, "bb": 2, "so": 1, "doubles": 1, "triples": 0}
        hitters[1]["season_2015"] = {"ab": 8, "h": 1, "r": 0, "rbi": 0, "hr": 0, "sb": 0, "bb": 0, "so": 3, "doubles": 0, "triples": 0}
        self.state.profile.save()

        # Pitchers tab
        pit_r, _ = self._call_xml("/arena_player_stats.view", params={"position": "PIT", "page": 1})
        pit_lb = pit_r.find("./leaderboard")
        self.assertIsNotNone(pit_lb)
        pit_cols = pit_r.findall("./leaderboard_columns/column")
        self.assertGreater(len(pit_cols), 5)
        self.assertEqual(pit_cols[0].attrib["name"], "name")
        self.assertEqual(pit_cols[0].attrib["display_name"], "PLAYER")
        self.assertIn("era", [c.attrib["name"] for c in pit_cols])
        pit_players = pit_lb.findall("./player")
        self.assertGreater(len(pit_players), 0)
        self.assertEqual(pit_lb.attrib.get("aaaaayahw_i"), str(len(pit_players)))
        for attr in ("item_player_id", "roster_player_id", "pos", "team_id", "name", "bat_hand", "throw_hand"):
            self.assertIn(attr, pit_players[0].attrib, f"Missing {attr} on PIT player row")
        for c in pit_cols:
            self.assertIn(c.attrib["name"], pit_players[0].attrib)
        pit_tot = pit_r.find("./my_stats")
        self.assertIsNotNone(pit_tot)
        self.assertEqual(pit_tot.attrib["ip"], "15.0")
        self.assertEqual(pit_tot.attrib["so"], "15")
        self.assertEqual(pit_tot.attrib["w"], "1")
        self.assertEqual(pit_tot.attrib["l"], "1")

        # Sorting by SO desc vs asc
        so_desc, _ = self._call_xml("/arena_player_stats.view", params={"position": "PIT", "sort_column": "so", "sort_order": "desc"})
        self.assertEqual(so_desc.findall("./leaderboard/player")[0].attrib["so"], "12")
        so_asc, _ = self._call_xml("/arena_player_stats.view", params={"position": "PIT", "sort_column": "so", "sort_order": "asc"})
        self.assertLessEqual(int(so_asc.findall("./leaderboard/player")[0].attrib["so"]), int(so_asc.findall("./leaderboard/player")[-1].attrib["so"]))

        # Pitchers page 2 (partial page must report dynamic row count)
        if int(pit_lb.attrib.get("total_pages", "1")) >= 2:
            p2_r, _ = self._call_xml("/arena_player_stats.view", params={"position": "PIT", "page": 2})
            p2_lb = p2_r.find("./leaderboard")
            self.assertIsNotNone(p2_lb)
            p2_players = p2_lb.findall("./player")
            self.assertGreater(len(p2_players), 0)
            self.assertLess(len(p2_players), 10)
            self.assertEqual(p2_lb.attrib.get("aaaaayahw_i"), str(len(p2_players)))

        # Position players tab
        pos_r, _ = self._call_xml("/arena_player_stats.view", params={"position": "POS", "page": 1})
        pos_lb = pos_r.find("./leaderboard")
        self.assertIsNotNone(pos_lb)
        pos_cols = pos_r.findall("./leaderboard_columns/column")
        self.assertEqual(pos_cols[0].attrib["name"], "name")
        self.assertEqual(pos_cols[0].attrib["display_name"], "PLAYER")
        self.assertIn("avg", [c.attrib["name"] for c in pos_cols])
        pos_players = pos_lb.findall("./player")
        self.assertGreater(len(pos_players), 0)
        self.assertEqual(pos_lb.attrib.get("aaaaayahw_i"), str(len(pos_players)))
        for c in pos_cols:
            self.assertIn(c.attrib["name"], pos_players[0].attrib)
        pos_tot = pos_r.find("./my_stats")
        self.assertIsNotNone(pos_tot)
        self.assertEqual(pos_tot.attrib["ab"], "18")
        self.assertEqual(pos_tot.attrib["h"], "5")
        self.assertEqual(pos_tot.attrib["hr"], "2")

        # Leaderboard routes must be reachable in handle_mlb16_dd_route
        lb_p, _ = self._call_xml("/leaderboard.view_arena_players", params={"position": "PIT", "page": 1})
        self.assertIsNotNone(lb_p.find("./leaderboard"))
        lb_t, _ = self._call_xml("/leaderboard.view_arena_teams")
        self.assertIsNotNone(lb_t.find("./leaderboard"))


if __name__ == "__main__":
    unittest.main()
