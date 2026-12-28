"""Unit and end-to-end loopback tests for MLB 16: The Show (BCUS01089) DD server."""

import base64
import json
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

from dd import load_catalog_items, load_item_metadata_xml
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
        daily_items = daily.findall("./items/item")
        self.assertGreaterEqual(len(daily_items), 1)
        self.assertTrue(int(daily_items[0].attrib.get("actionshot_id", "0")) > 0)
        self.assertTrue(bool(daily_items[0].attrib.get("actionshot_handle", "")))

        self._call_xml("/arena_team.create", params={"name": "Sluggers", "location": "Austin"})
        # Verify logo ETag / 304 caching
        st1, h1, b1 = _http_req(self.base, f"/arena_teams_data/{self.state.profile.player_id}/logo0.bin")
        self.assertEqual(st1, 200)
        self.assertGreater(len(b1), 0)
        etag = h1.get("ETag")
        self.assertTrue(etag)
        try:
            _http_req(self.base, f"/arena_teams_data/{self.state.profile.player_id}/logo0.bin", headers={"If-None-Match": etag})
            self.fail("Expected HTTP 304 for matching ETag")
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 304)

        # Verify 13 equipment slots returned by arena_player.view_items
        items_r, _ = self._call_xml("/arena_player.view_items")
        items_el = items_r.find("./items")
        self.assertIsNotNone(items_el)
        for s in range(1, 14):
            self.assertIn(f"item_id_{s}", items_el.attrib)
        # Equip slot 12 (0-based -> item_id_13)
        eq_r, _ = self._call_xml("/arena_player.equip_item", params={"item_id": 10000, "slot": 12})
        self.assertIn("item_id_13", eq_r.find("./items").attrib)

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
        cards = inv_r.findall("./items/item")
        self.assertGreater(len(cards), 0)
        self.assertTrue(int(cards[0].attrib.get("actionshot_id", "0")) > 0)
        self.assertTrue(bool(cards[0].attrib.get("actionshot_handle", "")))
        # Pick a non-DD-player card for quick-sell preview + commit
        cid = int(cards[0].attrib["id"])
        prev_r, _ = self._call_xml("/inventory.quick_sell", params={"item_id": cid, "is_preview": 1})
        earned = int(prev_r.find("./sale").attrib["stubs_earned"])
        self.assertGreater(earned, 0)
        sell_r, _ = self._call_xml("/inventory.quick_sell", params={"item_id": cid, "is_preview": 0})
        self.assertEqual(int(sell_r.find("./sale").attrib["stubs_earned"]), earned)
        self.assertEqual(int(sell_r.find("./sale").attrib["stubs"]), 9000 + earned)

        self._call_xml("/item.view_player", params={"item_player_id": cid})

    def test_captains_missions_conquest_br_and_mlb_game(self):
        self._call_xml("/arena_team.create", params={"name": "Sluggers", "location": "Austin"})

        # Captains / Factions
        fac_r, _ = self._call_xml("/faction.view", params={"faction_id": 2})
        self.assertEqual(fac_r.find("./factions").attrib["active_faction_id"], "2")
        store_r, _ = self._call_xml("/faction.view_store", params={"faction_id": 2})
        prods = store_r.findall("./products/product")
        self.assertGreaterEqual(len(prods), 1)
        pack_prod = prods[-1]
        pur_r, _ = self._call_xml("/faction.purchase_product", params={"faction_id": 2, "faction_product_id": pack_prod.attrib["faction_product_id"]})
        self.assertEqual(pur_r.find("./purchase").attrib["success"], "true")

        # Missions: "Create Your Dynasty" (1001) should be ready!
        q_r, _ = self._call_xml("/mlb_quest.view")
        q1001 = next(q for q in q_r.findall("./quests/quest") if q.attrib["mlb_quest_id"] == "1001")
        self.assertEqual(q1001.attrib["is_ready_index"], "1")
        adv_r, _ = self._call_xml("/mlb_quest.advance", params={"mlb_quest_id": 1001})
        self.assertEqual(adv_r.find("./advancement_results").attrib["status"], "ok")

        # Conquest
        cq_r, _ = self._call_xml("/arena_quests.view")
        self.assertGreaterEqual(len(cq_r.findall("./quests/quest/territory")), 30)
        cq_atk, _ = self._call_xml("/arena_quests.attack_empty", params={"terr_id_from": 1, "terr_id_to": 3})
        self.assertEqual(cq_atk.find("./quests/quest").attrib["owned_count"], "3")
        cq_sim, _ = self._call_xml("/arena_quests.sim", params={"terr_id_from": 1, "terr_id_to": 5})
        self.assertIsNotNone(cq_sim.find("./quests/quest").attrib.get("attacker_score"))
        self._call_xml("/arena_quests.skip_phase")

        # Battle Royale / Gauntlet
        price_r, _ = self._call_xml("/arena_gauntlet.get_gauntlet_price")
        self.assertEqual(price_r.find("./gauntlet_price").attrib["price"], "1500")
        pay_r, _ = self._call_xml("/arena_gauntlet.pay_gauntlet")
        self.assertEqual(pay_r.find("./gauntlet").attrib["success"], "true")
        picks_r, _ = self._call_xml("/arena_squad.view_picks")
        picks = picks_r.findall("./arena_lineups/card")
        if picks:
            self.assertTrue(int(picks[0].attrib.get("actionshot_id", "0")) > 0)
            self.assertTrue(bool(picks[0].attrib.get("actionshot_handle", "")))
            p_r, _ = self._call_xml("/arena_squad.pick_card", params={"item_mlb_player_id": picks[0].attrib["id"]})
            self.assertEqual(p_r.find("./arena_lineups").attrib["draft_state"], "1")
        self._call_xml("/arena_squad.view_rewards")
        self._call_xml("/arena_squad.delete_gauntlet")

        # Unified mlb_game.* + deserter
        g_r, _ = self._call_xml("/mlb_game.create", params={"is_complete": 1, "my_runs": 5, "opp_runs": 2, "my_hits": 9, "opp_hits": 4, "game_is_ai": 1})
        gid = g_r.find("./mlb_game").attrib["mlb_game_id"]
        gv_r, _ = self._call_xml("/mlb_game.view")
        self.assertGreaterEqual(int(gv_r.find("./games").attrib["count"]), 1)
        gd_r, _ = self._call_xml("/mlb_game.view_details", params={"mlb_game_id": gid})
        self.assertEqual(gd_r.find("./game_details").attrib["home_score"], "5")
        self._call_xml("/player.deserter_check")


if __name__ == "__main__":
    unittest.main()
