"""Route dispatcher covering all 345 MLB 16 PS3 service routes."""

import base64
import datetime
import hashlib
import re
import uuid

from dd import check_daily_login_xml, get_xi_cpu_team, handle_dd_route, load_catalog_items, load_item_metadata_xml
from xml_proto import MLB16_DEFAULT_FLS_KEY, bounded_int, elem, envelope, xml_text

# Complete set of dotted service routes loaded from BCUS01089 FRONTEND/SERVICES.XML.
KNOWN_ROUTES = frozenset({
    "announcement.list",
    "announcement.list_billboard_images",
    "announcement.list_main_menu_images",
    "arena_achievements.view",
    "arena_achievements.view_patches",
    "arena_audio.view",
    "arena_buy_stadiums.buy_stadium",
    "arena_buy_stadiums.unlocked_stadiums",
    "arena_buy_stadiums.view_stadiums",
    "arena_events.view",
    "arena_game.details",
    "arena_game.extra_innings",
    "arena_game.summary",
    "arena_gauntlet.get_gauntlet_price",
    "arena_gauntlet.pay_gauntlet",
    "arena_hall_of_fame.view",
    "arena_home.panels",
    "arena_lineup.assign_player",
    "arena_lineup.swap_defensive_position",
    "arena_lineup.view",
    "arena_matchups.list",
    "arena_pitching_rotation.assign_player",
    "arena_pitching_rotation.view",
    "arena_player.activate",
    "arena_player.create_dd_player",
    "arena_player.create_picks",
    "arena_player.equip_item",
    "arena_player.feed",
    "arena_player.feed_cards",
    "arena_player.release",
    "arena_player.unequip_item",
    "arena_player.update_active_roster",
    "arena_player.update_appearances",
    "arena_player.update_batting_lineups",
    "arena_player.update_pitching_rotations",
    "arena_player.update_stats",
    "arena_player.view",
    "arena_player.view_card",
    "arena_player.view_items",
    "arena_player.view_roster",
    "arena_player_stats.view",
    "arena_player_training.add_pitch",
    "arena_player_training.execute",
    "arena_player_training.view_pitches",
    "arena_player_training.view_players",
    "arena_player_training.view_training_info",
    "arena_quests.attack_empty",
    "arena_quests.challenge_team_view",
    "arena_quests.def_cards",
    "arena_quests.def_pick",
    "arena_quests.do_sim",
    "arena_quests.fight",
    "arena_quests.get_connected_capital",
    "arena_quests.get_connected_terr",
    "arena_quests.move",
    "arena_quests.reinforce",
    "arena_quests.restart",
    "arena_quests.sim",
    "arena_quests.skip_phase",
    "arena_quests.steal_fans_view",
    "arena_quests.view",
    "arena_records.view",
    "arena_squad.assign_player",
    "arena_squad.delete_gauntlet",
    "arena_squad.generate_lineup",
    "arena_squad.pick_card",
    "arena_squad.swap_player",
    "arena_squad.swap_position",
    "arena_squad.view_inventory",
    "arena_squad.view_lineup",
    "arena_squad.view_picks",
    "arena_squad.view_rewards",
    "arena_team.clear",
    "arena_team.create",
    "arena_team.destroy",
    "arena_team.edit_team",
    "arena_team.find_xi_teams",
    "arena_team.overview",
    "arena_team.update_uniform",
    "arena_team.upload_creation",
    "arena_team.validate_first_page",
    "arena_team.view",
    "arena_team.view_budget",
    "arena_team.view_by_team",
    "arena_team.view_friend_challenge",
    "arena_team.view_player",
    "arena_team.view_uniform",
    "arena_team_season.last_season",
    "arena_team_season.view",
    "arena_team_stats.view",
    "challenge.current",
    "challenge.post_stats",
    "challenge.view_leaderboard",
    "cloud_save.create",
    "cloud_save.destroy",
    "cloud_save.list",
    "content_update.latest",
    "content_update.latest_retirement",
    "document.list",
    "document.show",
    "document.view_by_title",
    "events.open_events",
    "events.overview",
    "faction.purchase_product",
    "faction.view",
    "faction.view_store",
    "game_option.view",
    "high_priority_news_updates.view",
    "hrd.my_stats",
    "hrd.post_stats",
    "hrd.view_stats",
    "hrd.view_stats_friends",
    "inventory.check_for_rewards",
    "inventory.open_pack",
    "inventory.quick_sell",
    "inventory.view",
    "inventory.view2",
    "inventory.view_collection",
    "inventory.view_packs",
    "item.view_player",
    "leaderboard.friends_view",
    "leaderboard.view",
    "leaderboard.view_arena_players",
    "leaderboard.view_arena_teams",
    "league.advance_season",
    "league.advance_season_options",
    "league.advance_series",
    "league.available_teams",
    "league.create",
    "league.details",
    "league.edit_division_name",
    "league.edit_league_name",
    "league.history",
    "league.list",
    "league.mine",
    "league.reassign_commissioner",
    "league.round_status",
    "league.start",
    "league.upload_roster",
    "league.view_create",
    "league.view_settings",
    "league_advancement_status.update",
    "league_advancement_status.view",
    "league_award.view",
    "league_batting_lineup.update_all",
    "league_batting_lineup.view_lineups",
    "league_bulletin_board.create",
    "league_bulletin_board.destroy",
    "league_bulletin_board.view",
    "league_coach.fire",
    "league_coach.hire",
    "league_coach.view",
    "league_commissioner_rating.create",
    "league_contract.offer",
    "league_contract.view",
    "league_contract.view_player",
    "league_contract.withdraw",
    "league_division.view_standing",
    "league_draft.check_status",
    "league_draft.draft_player",
    "league_draft.list",
    "league_draft.list_amateurs",
    "league_draft.queue_add_player",
    "league_draft.queue_remove_player",
    "league_draft.queue_swap_players",
    "league_draft.set_auto_draft",
    "league_draft.view",
    "league_event.view",
    "league_free_agent_pool.list",
    "league_free_agent_pool.release",
    "league_free_agent_pool.sign",
    "league_game.cancel",
    "league_game.details",
    "league_game.list",
    "league_game.next_game",
    "league_game.reset",
    "league_game.resolve",
    "league_game.sim_game",
    "league_game.start",
    "league_hof.view",
    "league_invite.create",
    "league_invite.league_view",
    "league_invite.reject",
    "league_invite.revoke",
    "league_invite.view",
    "league_leader.view",
    "league_lineup.assign_player",
    "league_lineup.swap_defensive_position",
    "league_lineup.view",
    "league_panel.view",
    "league_pitching_rotation.assign_player",
    "league_pitching_rotation.view",
    "league_player.change_division",
    "league_player.release",
    "league_player.update_batting_lineups",
    "league_player.update_pitching_rotations",
    "league_player.view",
    "league_player.view_card",
    "league_player.view_injuries",
    "league_player.view_roster",
    "league_player_stat.update",
    "league_player_stat.view",
    "league_playoff.view",
    "league_retirement.view",
    "league_role.list",
    "league_role.set_roles",
    "league_schedule.preview",
    "league_schedule.view",
    "league_scout.change_orders",
    "league_scout.fire",
    "league_scout.hire",
    "league_scout.view",
    "league_scout.view_players",
    "league_scout.view_prospect_info",
    "league_setting.update",
    "league_setting.view",
    "league_setting.view_game_options",
    "league_slider.download",
    "league_slider.update",
    "league_slider.view",
    "league_team.assign_slot",
    "league_team.drop",
    "league_team.fix_roster",
    "league_team.fix_rotation_and_lineups",
    "league_team.join",
    "league_team.list",
    "league_team.quit",
    "league_team.swap_slots",
    "league_team.toggle_all",
    "league_team.update_settings",
    "league_team.view",
    "league_team.view_settings",
    "league_team.view_users",
    "league_team_ranking.view",
    "league_team_stat.view",
    "league_trade.accept",
    "league_trade.cancel",
    "league_trade.list",
    "league_trade.propose",
    "league_trade.reject",
    "league_trade.view",
    "league_trade.vote",
    "league_trade_block.change_stance",
    "league_trade_block.set_player_block",
    "league_trade_block.update_view",
    "league_trade_block.view",
    "league_training.change_training",
    "league_training.view",
    "live_games.arena_cpu_roster",
    "live_games.calendar_view",
    "live_games.game_info",
    "live_games.games",
    "live_games.hotbar",
    "live_games.lineup",
    "live_games.more_info",
    "live_games.team_lineup",
    "live_games.ticker",
    "live_games.tickers",
    "lobby_channel.list_with_my_league_rooms",
    "lobby_channel.show",
    "lobby_channel_player.join",
    "lobby_channel_player.list",
    "lobby_channel_player.quit",
    "marketplace.cancel_order",
    "marketplace.submit_order",
    "marketplace.view",
    "marketplace.view_completed_orders",
    "marketplace.view_listing",
    "marketplace.view_my_orders",
    "mlb_game.create",
    "mlb_game.view",
    "mlb_game.view_details",
    "mlb_login.check_daily",
    "mlb_login.login",
    "mlb_login.post_update",
    "mlb_master.debug_operation",
    "mlb_players.original_teams",
    "mlb_players.player_changes",
    "mlb_players.vscpu_values",
    "mlb_quest.advance",
    "mlb_quest.complete",
    "mlb_quest.view",
    "pitcher_rotation_energy.update",
    "pitcher_rotation_energy.view",
    "player.batch_lookup",
    "player.batch_lookup_for_challenge",
    "player.deserter",
    "player.deserter_check",
    "player.hotbar_lookup_for_challenge",
    "player.info",
    "player.info_for_challenge",
    "player.vote",
    "player_archive.history",
    "player_complaint.create",
    "player_complaint.reasons",
    "player_creation.create",
    "player_creation.destroy",
    "player_creation.download",
    "player_creation.list",
    "player_creation_rating.create",
    "player_profile.update",
    "player_profile.view",
    "playnow_settings.view",
    "policy.accept",
    "policy.view",
    "rss_item.hotbar_top_headlines",
    "rss_item.show",
    "rss_item.top_headlines",
    "rss_item.top_headlines_by_provider",
    "rtts.update_stats",
    "rtts.view_stats",
    "server.get_ping_server",
    "server.select",
    "session.ping",
    "show_shop_product.buy",
    "show_shop_product.purchase_complete",
    "show_shop_product.redeem",
    "show_shop_product.view",
    "show_shop_product.view_psn",
    "sub_leaderboard.friends_view",
    "sub_leaderboard.view",
    "ticker.view",
    "ticker.view_by_game",
    "ticker.view_compact",
    "trophy.list",
    "twitter.player_feeds",
    "twitter.team_feeds",
    "uc_challenge.browse_options",
    "uc_challenge.check_fees",
    "uc_challenge.completed",
    "uc_challenge.create",
    "uc_challenge.destroy",
    "uc_challenge.download",
    "uc_challenge.flag",
    "uc_challenge.get_leaderboard_payouts",
    "uc_challenge.list",
    "uc_challenge.rate",
    "uc_challenge.start",
    "uc_challenge.tag_list",
    "uc_challenge.update_stats",
    "uc_challenge.view_stats",
    "uc_challenge_rating.create",
    "universal_profile.update",
    "universal_profile.update_lite",
    "universal_profile.view",
})


class Router:
    """Dispatches MLB 16 service routes to handlers and logs unhandled ones."""

    def __init__(self, profile, rosters, port, fls_port=None, log=print):
        self.profile = profile
        self.rosters = rosters
        self.port = port
        self.fls_port = fls_port if fls_port is not None else (port + 1)
        self.log = log
        self.session_uuid = str(uuid.uuid4())
        self.last_session_uuid = self.session_uuid
        self.private_key = MLB16_DEFAULT_FLS_KEY
        self.catalog_items = load_catalog_items(rosters.source_dir if rosters else None)
        self.item_metadata_xml = load_item_metadata_xml(rosters.source_dir if rosters else None)
        self.roster_players = rosters.load_players() if rosters else []

    def close(self):
        return

    @staticmethod
    def _extract_login_username(params, default_username):
        ticket_b64 = params.get("ticket", "")
        if ticket_b64:
            try:
                raw = base64.b64decode(str(ticket_b64).strip())
                if len(raw) >= 48 and raw[:10] == b"MLB16LOCAL":
                    name = raw[32:48].split(b"\x00", 1)[0].decode("utf-8", errors="ignore").strip()
                    if name:
                        return name[:16]
            except Exception:
                pass
        for key in ("username", "online_id"):
            val = str(params.get(key, "")).strip()
            if val:
                return val[:16]
        return str(default_username or "PS3Player")[:16]

    def base_url(self):
        return f"http://127.0.0.1:{self.port}"

    def _content_urls_xml(self):
        base = self.base_url().rstrip("/")
        return elem(
            "content_urls",
            children=(
                elem("content_url", {"name": "arena_teams"}, text=f"{base}/arena_teams_data/")
                + elem("content_url", {"name": "cloud_saves"}, text=f"{base}/cloud_saves_data/")
            ),
        )

    def _login_xml(self, params):
        self.profile.touch_login()
        login_name = self._extract_login_username(params, self.profile.username)
        player_id = int(self.profile.player_id)
        username = login_name
        sess_uuid = self.session_uuid
        self.last_session_uuid = sess_uuid

        now = datetime.datetime.now(datetime.timezone.utc)
        exp = (now + datetime.timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
        sig = hashlib.sha256(f"{sess_uuid}:{player_id}".encode()).hexdigest()

        login_data = elem("login_data", {
            "player_id": player_id,
            "player_name": username,
            "username": username,
            "has_team": 1 if self.profile.has_team() else 0,
        })
        fls_data = elem("fls_data", {
            "server_address": "127.0.0.1",
            "server_port": self.fls_port,
            "server_private_key": self.private_key,
            "ticket_session_uuid": sess_uuid,
            "ticket_signature": sig,
            "ticket_player_id": player_id,
            "ticket_username": username,
            "ticket_expiration_date": exp,
            "timezone": "UTC",
            "favorite_team_id": self.profile.data.get("favorite_team_id", 1),
            "telemetry_session_id": sess_uuid,
        })
        return login_data + fls_data + self._content_urls_xml() + elem("textures")

    def _player_profile_xml(self):
        return elem("player_profile", {
            "id": self.profile.player_id,
            "player_id": self.profile.player_id,
            "username": self.profile.username,
            "team_id": self.profile.data.get("favorite_team_id", 1),
            "skill_level_name": "All-Star",
            "last_login": self.profile.data.get("last_login", ""),
            "rating": self.profile.data.get("rating", 1500),
            "elo": self.profile.data.get("rating", 1500),
            "wins": self.profile.data.get("wins", 0),
            "losses": self.profile.data.get("losses", 0),
            "stubs": self.profile.stubs,
            "tickets": self.profile.tickets,
            "collection_boost": "0.0",
        })

    def _universal_profile_node_xml(self):
        from dd_mlb16 import _ensure_factions_state, _xp_level_stats

        fstate = _ensure_factions_state(self.profile)
        captains = fstate.get("captains") or {}
        active_idx = max(0, min(5, int(fstate.get("active_faction_id", 1)) - 1))
        faction_attrs = {}
        sum_cap_levels = 0
        sum_cap_xp = 0
        active_prog = 0
        active_cur = 0
        active_next = 500
        for idx in range(6):
            cap = captains.get(str(idx + 1)) or {}
            cxp = max(0, int(cap.get("xp", 0)))
            clvl, cprog, ccur, cnext = _xp_level_stats(cxp)
            sum_cap_levels += clvl
            sum_cap_xp += cxp
            faction_attrs[f"faction_{idx}_level"] = clvl
            faction_attrs[f"faction_{idx}_xp"] = cxp
            faction_attrs[f"client_faction_{idx}_xp"] = cxp
            faction_attrs[f"faction_{idx}_cur_level_xp"] = ccur
            faction_attrs[f"faction_{idx}_next_level_xp"] = cnext
            faction_attrs[f"faction_{idx}_level_prog"] = cprog
            if idx == active_idx:
                active_prog = cprog
                active_cur = ccur
                active_next = cnext
        total_xp = max(0, int(self.profile.data.get("profile_xp", 0)), sum_cap_xp)
        attrs = {
            "player_id": self.profile.player_id,
            "username": self.profile.username,
            "rating": self.profile.data.get("rating", 1500),
            "currency": self.profile.stubs,
            "client_currency_wallet_purchased": 0,
            "client_currency_wallet_earned": self.profile.stubs,
            "xp": total_xp,
            "client_xp": total_xp,
            "level": sum_cap_levels,
            "level_prog": active_prog,
            "cur_level_xp": active_cur,
            "next_level_xp": active_next,
            "cur_faction": active_idx,
            "faction_tickets": self.profile.tickets,
            "client_faction_tickets": self.profile.tickets,
        }
        attrs.update(faction_attrs)
        return elem("universal_profile", attrs)

    def _universal_profile_xml(self):
        universal_profile_el = self._universal_profile_node_xml()
        screens = self.profile.get_tutorial_screens()
        screen_children = "".join(elem("screen", {"name": name}) for name in screens)
        tutorial_screens_el = elem("tutorial_screens", children=screen_children)
        tags = self.profile.get_new_tags()
        tag_children = "".join(elem("tag", {"name": name}) for name in tags)
        new_tags_el = elem("new_tags", children=tag_children)
        return (
            universal_profile_el
            + tutorial_screens_el
            + elem("last_five_games")
            + elem("tendency_games")
            + elem("player_history")
            + new_tags_el
        )

    def dispatch(self, route, params, files, session_uuid=None):
        """Return (xml_bytes, handled_bool)."""
        if not route:
            return envelope(""), False

        self.last_session_uuid = session_uuid or self.session_uuid

        # --- Auth & session ---
        if route == "mlb_login.login":
            return envelope(self._login_xml(params)), True
        if route == "mlb_login.post_update":
            return envelope(self._player_profile_xml() + self._content_urls_xml() + elem("textures")), True
        if route == "mlb_login.check_daily":
            return envelope(
                check_daily_login_xml(
                    self.profile,
                    roster_players=self.roster_players,
                    catalog_items=self.catalog_items,
                )
            ), True
        if route == "session.ping":
            return envelope(elem("session", {"alive": 1, "status": "ok"})), True
        if route == "server.get_ping_server":
            return envelope(elem("ping_server", {"address": "127.0.0.1", "port": self.port})), True

        # --- Startup policies, announcements & content updates ---
        if route == "policy.view":
            accepted = 1 if self.profile.data.get("policy_accepted", True) else 0
            return envelope(elem("policy", {"policy_type": params.get("policy_type", "EULA"), "is_accepted": accepted})), True
        if route == "policy.accept":
            self.profile.data["policy_accepted"] = True
            self.profile.save()
            return envelope(elem("policy", {"policy_type": params.get("policy_type", "EULA"), "is_accepted": 1})), True
        if route == "announcement.list":
            msg = elem("announcement", {
                "id": 1,
                "subject": "MLB 16 Local Server",
                "title": "MLB 16 Local Server",
            }, text="Connected to local loopback server (BCUS01089).")
            return envelope(elem("announcement_list", {"count": 1}, msg)), True
        if route == "high_priority_news_updates.view":
            return envelope(elem("news", {"count": 0})), True
        if route == "content_update.latest":
            cu_type = str(params.get("content_update_type", "")).upper()
            kind = "retirement" if "RETIRE" in cu_type else "latest"
            return envelope(self.rosters.manifest_xml(self.base_url(), kind)), True
        if route == "content_update.latest_retirement":
            return envelope(self.rosters.manifest_xml(self.base_url(), "retirement")), True
        if route == "playnow_settings.view":
            return envelope(elem("playnow_settings")), True
        if route == "game_option.view":
            return envelope(elem("game_options")), True

        # --- Player / universal profiles ---
        if route == "player_profile.view":
            return envelope(self._player_profile_xml()), True
        if route == "player_profile.update":
            if "favorite_team_id" in params:
                self.profile.data["favorite_team_id"] = bounded_int(params["favorite_team_id"], 1)
                self.profile.save()
            return envelope(self._player_profile_xml()), True

        if route.startswith("universal_profile."):
            if route == "universal_profile.view":
                xi = get_xi_cpu_team(params.get("player_id"))
                if xi is not None:
                    opp_el = elem("universal_profile", {
                        "player_id": xi["player_id"],
                        "username": xi["team_user"],
                        "rating": xi["team_rating"],
                        "currency": 0,
                        "client_currency_wallet_purchased": 0,
                        "client_currency_wallet_earned": 0,
                        "xp": 0,
                        "level": 1,
                        "level_prog": 0,
                        "cur_level_xp": 0,
                        "next_level_xp": 1000,
                    })
                    return envelope(
                        opp_el
                        + elem("tutorial_screens")
                        + elem("last_five_games")
                        + elem("tendency_games")
                        + elem("player_history")
                        + elem("new_tags")
                    ), True
            if route in ("universal_profile.update", "universal_profile.update_lite"):
                raw_data = params.get("data")
                if not raw_data and files and "data" in files:
                    raw_data = files["data"].get("data")
                if raw_data:
                    self.profile.merge_tutorial_screens_from_xml(raw_data)
                    self.profile.merge_new_tags_from_xml(raw_data)
                    raw_text = raw_data.decode("utf-8", errors="ignore") if isinstance(raw_data, (bytes, bytearray)) else str(raw_data)
                    m_fac = re.search(r'\bcur_faction\s*=\s*"(\d+)"', raw_text)
                    if m_fac:
                        cf = int(m_fac.group(1))
                        if 0 <= cf <= 5:
                            from dd_mlb16 import _ensure_factions_state

                            fstate = _ensure_factions_state(self.profile)
                            fstate["active_faction_id"] = cf + 1
                            self.profile.save()
            return envelope(self._universal_profile_xml()), True

        # --- Diamond Dynasty (MLB 16 extensions + shared core) ---
        dd_inner = handle_dd_route(
            route,
            self.profile,
            params,
            files,
            catalog_items=self.catalog_items,
            roster_players=self.roster_players,
            item_metadata_xml=self.item_metadata_xml,
        )
        if dd_inner is not None:
            if isinstance(dd_inner, tuple):
                inner_xml = dd_inner[0]
                status_id = int(dd_inner[1])
                msg = dd_inner[2] if len(dd_inner) >= 3 else ("Successful completion." if status_id == 0 else "Error")
                if status_id == 0 and route in ("mlb_quest.complete", "mlb_quest.advance"):
                    inner_xml = inner_xml + self._universal_profile_node_xml()
                return envelope(inner_xml, status_id=status_id, message=msg), True
            if route in ("mlb_quest.complete", "mlb_quest.advance"):
                dd_inner = dd_inner + self._universal_profile_node_xml()
            return envelope(dd_inner), True

        # --- HotBar / player lookup / live games / RSS ---
        if route in (
            "player.batch_lookup",
            "player.batch_lookup_for_challenge",
            "player.hotbar_lookup_for_challenge",
        ):
            raw_usernames = str(params.get("usernames", "") or "")
            requested = [u.strip().lower() for u in raw_usernames.split(",") if u.strip()]
            local_username = str(self.profile.username)
            children = ""
            if requested and local_username.lower() in requested:
                rating = self.profile.data.get("rating", 1500)
                children = elem("player", {
                    "id": self.profile.player_id,
                    "player_id": self.profile.player_id,
                    "username": local_username,
                    "skill_level_name": "All-Star",
                    "presence": "ONLINE",
                    "rating": rating,
                    "elo": rating,
                })
            return envelope(elem("players", children=children)), True
        if route in ("player.info", "player.info_for_challenge"):
            rating = self.profile.data.get("rating", 1500)
            return envelope(elem("player", {
                "id": self.profile.player_id,
                "player_id": self.profile.player_id,
                "username": self.profile.username,
                "elo": rating,
                "rating": rating,
                "skill_level_name": "All-Star",
                "presence": "ONLINE",
            })), True
        if route in ("live_games.hotbar", "live_games.ticker", "live_games.tickers", "live_games.games"):
            date_str = params.get("date") or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
            return envelope(elem("games", {"date": date_str, "count": 0})), True
        if route in ("rss_item.top_headlines", "rss_item.hotbar_top_headlines"):
            return envelope(elem("rss_providers", {"count": 0})), True
        if route == "rss_item.top_headlines_by_provider":
            return envelope(elem("rss_provider", {"count": 0}) + elem("rss_items", {"count": 0})), True

        # --- Cloud saves ---
        if route == "cloud_save.list":
            saves = self.profile.data.get("cloud_saves", [])
            rows = "".join(elem("cloud_save", s) for s in saves)
            return envelope(elem("cloud_saves", {"count": len(saves)}, rows)), True
        if route in ("cloud_save.create", "cloud_save.destroy"):
            return envelope(elem("cloud_save", {"status": "ok"})), True

        # --- Safe stubs for non-DD routes (incl. Online Franchise league.*) ---
        if route in KNOWN_ROUTES:
            root_tag = xml_text(route.split(".")[0], 32)
            return envelope(elem(root_tag, {"count": 0, "total_pages": 0})), True

        return envelope(""), False
