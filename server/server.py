"""Loopback HTTP/1.1 service for MLB 16: The Show (BCUS01089).

Inspired by ChronoRixun's show20-pc/server/server.py, adapted to MLB 16 PS3's
native HTTP/XML REST protocol (zero external Python dependencies required).

Example:
    python -B server/server.py --port 10215 --profile player
"""

import argparse
import ctypes
import datetime
import hashlib
import http.cookies
import json
import mimetypes
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

_SERVER_DIR = str(Path(__file__).resolve().parent)
if _SERVER_DIR not in sys.path:
    sys.path.insert(0, _SERVER_DIR)

from dd import DEFAULT_STUBS, DEFAULT_TICKETS, LocalProfile, dd_player_xml_for_team, get_logo_bytes_for_team, team_xml_for_id
from fls import FLSServer
from rosters import RosterStore
from routes import KNOWN_ROUTES, Router
from xml_proto import MLB16_DEFAULT_FLS_KEY, ServiceRegistry, elem, envelope, parse_request_data

ROOT = Path(__file__).resolve().parent
DEFAULT_PORT = 10218
DEFAULT_PROFILES_DIR = ROOT / "profiles"
DEFAULT_CONTENT_DIR = ROOT / "content"
_LOGO_PATH_RE = re.compile(r"^(?:/arena_teams_data/(\d+))?/logo(\d+)\.bin$")
_TEAM_XML_PATH_RE = re.compile(r"^/arena_teams_data/(\d+)/team\.xml$")
_PLAYER_XML_PATH_RE = re.compile(r"^(?:/arena_teams_data/(\d+))?/player\.xml$")


def _start_pid_watcher(httpd, pid, log_fn=None):
    """Spawn a daemon thread that shuts down httpd when the given PID exits."""
    def _watch():
        if log_fn:
            log_fn(f"[watch] Monitoring game PID {pid}")
        if os.name == "nt":
            synchronize = 0x00100000
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(synchronize, False, int(pid))
            if handle:
                try:
                    while True:
                        res = kernel32.WaitForSingleObject(handle, 1000)
                        if res == 0:  # WAIT_OBJECT_0
                            break
                        if res == 0xFFFFFFFF:  # WAIT_FAILED
                            break
                finally:
                    kernel32.CloseHandle(handle)
        else:
            while True:
                try:
                    os.kill(int(pid), 0)
                except ProcessLookupError:
                    break
                except PermissionError:
                    pass
                time.sleep(1.0)
        if log_fn:
            log_fn(f"[watch] Game PID {pid} exited; shutting down local server.")
        try:
            httpd.shutdown()
        except Exception:
            pass

    t = threading.Thread(target=_watch, name=f"pid-watch-{pid}", daemon=True)
    t.start()
    return t


class ServerState:
    def __init__(self, *, profile, rosters, registry, router, fls_server=None, verbose=False, log_fp=None, allow_watch_pid=False):
        self.profile = profile
        self.rosters = rosters
        self.registry = registry
        self.router = router
        self.fls_server = fls_server
        self.verbose = verbose
        self.log_fp = log_fp
        self.allow_watch_pid = bool(allow_watch_pid)
        self.httpd = None
        self.watched_pid = None
        self.lock = threading.RLock()
        self.request_count = 0
        self.unhandled_routes = []

    def log(self, message):
        ts = datetime.datetime.now().strftime("%H:%M:%S")
        line = f"[{ts}] {message}"
        with self.lock:
            print(line, flush=True)
            if self.log_fp is not None:
                self.log_fp.write(line + "\n")
                self.log_fp.flush()


def make_handler(state):
    class MLB16Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format, *args):
            # All request logging goes through state.log()
            return

        def log_error(self, format, *args):
            state.log(f"[HTTP-ERR] {format % args}")

        def _send_bytes(self, status, content_type, body, extra_headers=None):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            if body:
                self.wfile.write(body)

        def _handle_request(self):
            content_len = 0
            raw_cl = self.headers.get("Content-Length")
            if raw_cl:
                try:
                    content_len = max(0, int(raw_cl))
                except ValueError:
                    content_len = 0
            # Guard against absurd body sizes on loopback
            if content_len > 64 * 1024 * 1024:
                self._send_bytes(413, "text/plain", b"Payload too large")
                return
            body = self.rfile.read(content_len) if content_len > 0 else b""
            clean_path, params, files = parse_request_data(
                self.path, self.headers.get("Content-Type", ""), body
            )


            # Health endpoint for launcher scripts and tests
            if clean_path == "/health":
                health = {
                    "ok": True,
                    "title": "BCUS01089",
                    "profile": state.profile.username,
                    "has_team": state.profile.has_team(),
                    "stubs": state.profile.stubs,
                    "requests": state.request_count,
                    "services_xml_loaded": state.registry.loaded_count,
                    "roster_files": sorted(state.rosters.files.keys()),
                    "fls_port": state.fls_server.port if state.fls_server else None,
                    "fls_hellos": state.fls_server.hello_count if state.fls_server else 0,
                }

                payload = json.dumps(health).encode("utf-8")
                self._send_bytes(200, "application/json;charset=utf-8", payload)
                return

            # Game-PID auto-shutdown watchdog (opt-in via --allow-watch-pid)
            if clean_path == "/_watch_pid" and self.command == "GET":
                if not state.allow_watch_pid:
                    self._send_bytes(403, "text/plain", b"disabled")
                    return
                raw_pid = str(params.get("pid", "")).strip()
                if not raw_pid.isdigit() or int(raw_pid) <= 0:
                    self._send_bytes(400, "text/plain", b"invalid pid")
                    return
                pid = int(raw_pid)
                with state.lock:
                    should_start = (state.watched_pid is None and state.httpd is not None)
                    if should_start:
                        state.watched_pid = pid
                if should_start:
                    _start_pid_watcher(state.httpd, pid, log_fn=state.log)
                self._send_bytes(200, "text/plain", f"watching {pid}\n".encode("ascii"))
                return

            # Static local content/roster serving
            if clean_path.startswith("/content/"):
                rel = clean_path[len("/content/"):]
                info = state.rosters.get_file(rel)
                if info is None:
                    self._send_bytes(404, "text/plain", b"Not found")
                    return
                ctype = mimetypes.guess_type(info["name"])[0] or "application/octet-stream"
                data = info["path"].read_bytes()
                state.log(f"CONTENT {info['name']} ({len(data)} bytes)")
                self._send_bytes(200, ctype, data)
                return

            # Binary DD logo assets (/arena_teams_data/<team_id>/logo<N>.bin or /logo<N>.bin)
            logo_match = _LOGO_PATH_RE.match(clean_path)
            if logo_match:
                team_id_str, slot = logo_match.group(1), logo_match.group(2)
                req_tid = int(team_id_str) if team_id_str is not None else None
                data = get_logo_bytes_for_team(state.profile, req_tid, slot)
                tid_label = f"team_id={team_id_str} " if team_id_str is not None else ""
                if not data:
                    state.log(f"LOGO {tid_label}slot={slot} -> 404 (none)")
                    self._send_bytes(404, "text/plain", b"Not found")
                else:
                    # Always return 200 OK with body instead of 304 + empty body:
                    # MLB 16's func_00722F20 skips cellHttpResponseGetStatusCode when
                    # recvd == 0, leaving status_code == 0 and stalling 30s per logo
                    # (keeps ShowNetworkTraffic spinning and online_mgr+0xA8 busy,
                    # which causes ARENAMUG to return NULL).
                    etag = hashlib.md5(data).hexdigest()
                    state.log(f"LOGO {tid_label}slot={slot} ({len(data)} bytes, etag={etag})")
                    self._send_bytes(200, "application/octet-stream", data, extra_headers={"ETag": etag})
                return

            # Static/cached DD team.xml (/arena_teams_data/<team_id>/team.xml)
            team_xml_match = _TEAM_XML_PATH_RE.match(clean_path)
            if team_xml_match:
                team_id = int(team_xml_match.group(1))
                with state.lock:
                    state.request_count += 1
                    xml_body = envelope(
                        team_xml_for_id(
                            state.profile,
                            team_id,
                            roster_players=state.router.roster_players,
                        )
                    )
                state.log(f"TEAM_XML team_id={team_id} ({len(xml_body)}B)")
                extra = {
                    "Set-Cookie": f"_mlb16_session={state.router.session_uuid}; Path=/",
                }
                self._send_bytes(200, "application/xml;charset=utf-8", xml_body, extra_headers=extra)
                return

            # Static/cached DD player.xml (/arena_teams_data/<team_id>/player.xml or bare /player.xml, client buffer is 0x2000B)
            player_xml_match = _PLAYER_XML_PATH_RE.match(clean_path)
            if player_xml_match:
                team_id = int(player_xml_match.group(1)) if player_xml_match.group(1) is not None else state.profile.player_id
                with state.lock:
                    state.request_count += 1
                    xml_body = envelope(
                        dd_player_xml_for_team(
                            state.profile,
                            team_id,
                            catalog_items=state.router.catalog_items,
                        )
                    )
                state.log(f"PLAYER_XML team_id={team_id} ({len(xml_body)}B)")
                extra = {
                    "Set-Cookie": f"_mlb16_session={state.router.session_uuid}; Path=/",
                }
                self._send_bytes(200, "application/xml;charset=utf-8", xml_body, extra_headers=extra)
                return

            route = state.registry.resolve(clean_path)

            # WWS JSON telemetry endpoint (/games/<uuid>/telemetry)
            if route == "wws.telemetry":
                with state.lock:
                    state.request_count += 1
                state.log(f"{self.command} {clean_path} -> wws.telemetry (200 OK JSON)")
                self._send_bytes(200, "application/json;charset=utf-8", b'{"status":"ok"}')
                return

            # Extract per-request multi-user session UUID (header or cookie)
            req_session_uuid = (self.headers.get("X-Session-UUID") or "").strip() or None
            if not req_session_uuid:
                raw_cookie = self.headers.get("Cookie")
                if raw_cookie:
                    c = http.cookies.SimpleCookie()
                    try:
                        c.load(raw_cookie)
                        if "_mlb16_session" in c:
                            req_session_uuid = c["_mlb16_session"].value.strip() or None
                    except Exception:
                        pass

            with state.lock:
                state.request_count += 1
                xml_body, handled = state.router.dispatch(route, params, files, session_uuid=req_session_uuid)
                active_session_uuid = state.router.last_session_uuid
                if not handled:
                    tag = f"{self.command} {clean_path} -> {route}"
                    if tag not in state.unhandled_routes:
                        state.unhandled_routes.append(tag)

            if handled:
                if state.verbose:
                    state.log(
                        f"{self.command} {clean_path} [{route}] "
                        f"params={sorted(params.keys())} files={sorted(files.keys())} -> {len(xml_body)}B"
                    )
                else:
                    state.log(f"{self.command} {clean_path} -> {route} ({len(xml_body)}B)")
            else:
                state.log(
                    f"[UNHANDLED] {self.command} {clean_path} (resolved={route}) "
                    f"params={sorted(params.keys())} files={sorted(files.keys())} -> empty OK"
                )

            extra = {
                "Set-Cookie": f"_mlb16_session={active_session_uuid}; Path=/",
            }
            self._send_bytes(200, "application/xml;charset=utf-8", xml_body, extra_headers=extra)

        def do_GET(self):
            self._handle_request()

        def do_POST(self):
            self._handle_request()

        def do_PUT(self):
            self._handle_request()

        def do_DELETE(self):
            self._handle_request()

    return MLB16Handler


def create_server(
    *,
    host="127.0.0.1",
    port=DEFAULT_PORT,
    fls_port=None,
    profile_dir=DEFAULT_PROFILES_DIR,
    profile_name="player",
    online_id="PS3Player",
    stubs=DEFAULT_STUBS,
    tickets=DEFAULT_TICKETS,
    services_xml=None,
    roster_source=None,
    verbose=False,
    log_fp=None,
    allow_watch_pid=False,
    league_db_path=None,
    league_trace_dir=None,
):
    rosters = RosterStore(roster_source)
    profile = LocalProfile.from_name(
        profile_dir,
        profile_name,
        online_id=online_id,
        stubs=stubs,
        tickets=tickets,
        roster_players=rosters.load_players(),
    )
    registry = ServiceRegistry(known_routes=KNOWN_ROUTES, services_xml=services_xml)
    # Create server first so port=0 resolves to the actual bound ephemeral port
    httpd = ThreadingHTTPServer((host, port), BaseHTTPRequestHandler)
    actual_port = httpd.server_address[1]
    bind_fls_port = fls_port if fls_port is not None else (0 if port == 0 else actual_port + 1)
    fls_server = FLSServer(
        host=host,
        port=bind_fls_port,
        private_key=MLB16_DEFAULT_FLS_KEY,
        verbose=verbose,
    )
    router = Router(
        profile,
        rosters,
        actual_port,
        fls_port=fls_server.port,
    )
    state = ServerState(
        profile=profile, rosters=rosters, registry=registry,
        router=router, fls_server=fls_server, verbose=verbose, log_fp=log_fp,
        allow_watch_pid=allow_watch_pid,
    )
    state.httpd = httpd
    router.log = state.log
    fls_server.log = state.log
    fls_server.start()
    httpd.RequestHandlerClass = make_handler(state)
    httpd.fls_server = fls_server
    orig_server_close = httpd.server_close

    def _wrapped_server_close():
        try:
            router.close()
        finally:
            orig_server_close()

    httpd.server_close = _wrapped_server_close
    return httpd, state


def main(argv=None):
    parser = argparse.ArgumentParser(description="Local loopback server for MLB 16: The Show (BCUS01089)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="TCP port on 127.0.0.1 (default: 10218)")
    parser.add_argument("--fls-port", type=int, default=None, help="TCP port for 989fls session server (default: HTTP port + 1)")
    parser.add_argument("--profile", default="player", help="Profile save name under server/profiles/ (default: player)")
    parser.add_argument("--profile-dir", default=str(DEFAULT_PROFILES_DIR), help="Directory for profile JSON files")
    parser.add_argument("--online-id", default="PS3Player", help="Local PSN online ID (default: PS3Player)")
    parser.add_argument("--stubs", type=int, default=DEFAULT_STUBS, help="Starting Stubs for new profiles")
    parser.add_argument("--tickets", type=int, default=DEFAULT_TICKETS, help="Starting Tickets for new profiles")
    parser.add_argument("--services-xml", default=None, help="Optional path to extracted frontend/services.xml")
    parser.add_argument("--roster-source", default=None, help="Optional folder with local roster/content files")
    parser.add_argument("--log-file", default=None, help="Optional log file path")
    parser.add_argument("--verbose", action="store_true", help="Log request parameter names and file keys")
    parser.add_argument("--allow-watch-pid", action="store_true", help="Enable GET /_watch_pid?pid=<pid> auto-shutdown when the game exits")
    parser.add_argument("--league-db", default=None, help="SQLite DB path for Online Franchise leagues (default: <profile-dir>/leagues.db)")
    parser.add_argument("--league-trace-dir", default=None, help="Optional directory to dump Online Franchise XML/JSON diagnostic traces")
    args = parser.parse_args(argv)

    services_xml = args.services_xml
    if services_xml is None and (DEFAULT_CONTENT_DIR / "services.xml").is_file():
        services_xml = DEFAULT_CONTENT_DIR / "services.xml"

    roster_source = args.roster_source
    if roster_source is None and DEFAULT_CONTENT_DIR.is_dir():
        roster_source = DEFAULT_CONTENT_DIR

    log_fp = None
    httpd = None
    if args.log_file:
        log_path = Path(args.log_file)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_fp = log_path.open("a", encoding="utf-8")

    try:
        httpd, state = create_server(
            host="127.0.0.1",
            port=args.port,
            fls_port=args.fls_port,
            profile_dir=args.profile_dir,
            profile_name=args.profile,
            online_id=args.online_id,
            stubs=args.stubs,
            tickets=args.tickets,
            services_xml=services_xml,
            roster_source=roster_source,
            verbose=args.verbose,
            log_fp=log_fp,
            allow_watch_pid=args.allow_watch_pid,
            league_db_path=args.league_db,
            league_trace_dir=args.league_trace_dir,
        )
        state.log(
            f"[mlb16] Listening on http://127.0.0.1:{httpd.server_address[1]} "
            f"(fls=127.0.0.1:{httpd.fls_server.port}, profile={args.profile}, online_id={args.online_id}, "
            f"services_xml={state.registry.loaded_count}, rosters={len(state.rosters.files)})"
        )
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n[mlb16] Shutting down.")
    finally:
        if httpd is not None and getattr(httpd, "fls_server", None) is not None:
            httpd.fls_server.shutdown()
        if log_fp is not None:
            log_fp.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
