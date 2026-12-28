"""XML envelope, multipart/form-data parsing, and services.xml routing for MLB 16 (PS3)."""

import re
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

MLB16_MULTIPART_BOUNDARY = "t3h_bouNdaRY__41C6588A_F96A_454c_9127_6560EA204F79"
MLB16_DEFAULT_SERVER_KEY = "PJx9SEB7f7Lz9LGpLXjFG2VH"
# 32-byte raw ASCII key for 989fls AES-256-ECB (func_0070950C -> func_00718108 mode=3)
MLB16_DEFAULT_FLS_KEY = "0123456789abcdef0123456789abcdef"

ATTRIBUTE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,63}$")
ROUTE_NAME = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*){1,3}$")


def xml_text(value, limit=4096):
    """Sanitize arbitrary values into valid XML 1.0 character data."""
    text = str(value)
    if len(text) > limit:
        text = text[:limit]
    return "".join(
        ch for ch in text
        if ch in ("\t", "\n", "\r") or (0x20 <= ord(ch) <= 0xD7FF) or (0xE000 <= ord(ch) <= 0xFFFD)
    )


def attr_str(attrs):
    if not attrs:
        return ""
    parts = []
    for key, val in attrs.items():
        if val is None or not ATTRIBUTE_NAME.match(str(key)):
            continue
        parts.append(f"{key}={quoteattr(xml_text(val))}")
    return (" " + " ".join(parts)) if parts else ""


def elem(tag, attrs=None, children="", text=None):
    """Build a compact XML element string."""
    a = attr_str(attrs)
    if text is not None:
        return f"<{tag}{a}>{escape(xml_text(text))}</{tag}>"
    if children:
        return f"<{tag}{a}>{children}</{tag}>"
    return f"<{tag}{a}/>"


def envelope(inner_xml="", status_id=0, message="Successful completion."):
    """Wrap response XML in the exact MLB 16 PS3 <result>/<response> envelope."""
    resp_xml = f"<response>{inner_xml}</response>" if inner_xml else "<response/>"
    body = (
        '<?xml version="1.0" encoding="utf-8"?>'
        "<result>"
        f"<status><id>{int(status_id)}</id><message>{escape(xml_text(message, 512))}</message></status>"
        f"{resp_xml}"
        "</result>"
    )
    return body.encode("utf-8")


def bounded_int(value, default=0, minimum=0, maximum=0x7FFFFFFF):
    if value is None or isinstance(value, bool):
        return default
    try:
        num = int(str(value).strip())
    except (TypeError, ValueError):
        return default
    if num < minimum:
        return minimum
    if num > maximum:
        return maximum
    return num


def _extract_boundary(content_type):
    if not content_type:
        return None
    for part in content_type.split(";"):
        part = part.strip()
        if part.lower().startswith("boundary="):
            b = part[9:].strip()
            if len(b) >= 2 and b[0] == '"' and b[-1] == '"':
                b = b[1:-1]
            return b
    return None


def parse_multipart(body, boundary):
    """Parse multipart/form-data (including MLB 16's custom boundary) into (params, files)."""
    params = {}
    files = {}
    if not body or not boundary:
        return params, files

    delim = ("--" + boundary).encode("utf-8")
    sections = body.split(delim)
    for section in sections[1:]:
        if section.startswith(b"--"):
            break
        if section.startswith(b"\r\n"):
            section = section[2:]
        elif section.startswith(b"\n"):
            section = section[1:]
        if not section:
            continue

        if b"\r\n\r\n" in section:
            head_raw, payload = section.split(b"\r\n\r\n", 1)
            if payload.endswith(b"\r\n"):
                payload = payload[:-2]
        elif b"\n\n" in section:
            head_raw, payload = section.split(b"\n\n", 1)
            if payload.endswith(b"\n"):
                payload = payload[:-1]
        else:
            continue

        headers = {}
        for line in head_raw.decode("utf-8", errors="replace").splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()

        disp = headers.get("content-disposition", "")
        name_m = re.search(r'name="([^"]+)"', disp)
        if not name_m:
            continue
        field_name = name_m.group(1)
        file_m = re.search(r'filename="([^"]*)"', disp)
        if file_m:
            files[field_name] = {
                "filename": file_m.group(1),
                "content_type": headers.get("content-type", "application/octet-stream"),
                "data": payload,
            }
        else:
            params[field_name] = payload.decode("utf-8", errors="replace")
    return params, files


def parse_request_data(path, content_type, body):
    """Extract (clean_path, params_dict, files_dict) from query string + POST body."""
    parsed = urllib.parse.urlsplit(path)
    clean_path = parsed.path or "/"
    params = {}
    files = {}

    for k, vs in urllib.parse.parse_qs(parsed.query, keep_blank_values=True).items():
        if vs:
            params[k] = vs[-1]

    if body:
        ct_low = (content_type or "").lower()
        if "multipart/form-data" in ct_low or MLB16_MULTIPART_BOUNDARY.encode("ascii") in body[:256]:
            boundary = _extract_boundary(content_type) or MLB16_MULTIPART_BOUNDARY
            mp_params, mp_files = parse_multipart(body, boundary)
            params.update(mp_params)
            files.update(mp_files)
        elif "application/x-www-form-urlencoded" in ct_low or (b"=" in body and not body.lstrip().startswith((b"<", b"{"))):
            try:
                text = body.decode("utf-8", errors="replace")
                for k, vs in urllib.parse.parse_qs(text, keep_blank_values=True).items():
                    if vs:
                        params[k] = vs[-1]
            except Exception:
                pass
    return clean_path, params, files


def _normalize_uri_key(uri):
    path = urllib.parse.urlsplit(uri or "/").path.strip("/")
    if path.lower().endswith(".xml"):
        path = path[:-4]
    return path.lower()


def _uri_to_regex(uri_pattern):
    norm = _normalize_uri_key(uri_pattern)
    if not norm:
        return None
    # Support Rails-style :id or {id} or %d / %s placeholders in services.xml URIs.
    tokens = re.split(r"(:[A-Za-z_][A-Za-z0-9_]*|\{[^}]+\}|%[ds])", norm)
    parts = []
    for tok in tokens:
        if not tok:
            continue
        if tok.startswith(":") or (tok.startswith("{") and tok.endswith("}")) or tok in ("%d", "%s"):
            parts.append("([^/]+)")
        else:
            parts.append(re.escape(tok))
    return re.compile("^" + "".join(parts) + "$", re.IGNORECASE)


def _singularize(word):
    """Basic Rails-style singularizer for MLB 16 controller paths (e.g. mlb_logins -> mlb_login)."""
    w = word.lower()
    if len(w) <= 2:
        return w
    if w.endswith(("ss", "us", "is")):
        return w
    if w.endswith("ies") and len(w) > 3:
        return w[:-3] + "y"
    if w.endswith(("shes", "ches", "xes", "ses")) and len(w) > 4:
        return w[:-2]
    if w.endswith("s"):
        return w[:-1]
    return w


ACTION_ALIASES = {
    "ticker": "tickers",
}


class ServiceRegistry:
    """Maps incoming HTTP paths to MLB 16 dotted service names.

    When the player provides frontend/services.xml (extracted from the disc),
    exact/templated URIs from that file take priority. Otherwise, a smart
    fallback resolves dotted, slash, and version-prefixed paths automatically.
    """

    def __init__(self, known_routes=(), services_xml=None):
        self.known_routes = set(known_routes)
        self.exact_map = {}
        self.pattern_map = []
        self.loaded_count = 0
        if services_xml:
            self.load_services_xml(services_xml)

    def load_services_xml(self, path):
        xml_path = Path(path)
        tree = ET.parse(xml_path)
        root = tree.getroot()
        count = 0
        for node in root.iter():
            tag = node.tag.split("}")[-1].lower()
            if tag != "service":
                continue
            name = (node.attrib.get("name") or "").strip()
            uri = (node.attrib.get("uri") or "").strip()
            if not name or not uri:
                for child in node:
                    ctag = child.tag.split("}")[-1].lower()
                    if ctag == "name" and not name and child.text:
                        name = child.text.strip()
                    elif ctag == "uri" and not uri and child.text:
                        uri = child.text.strip()
            if not name or not uri:
                continue
            norm = _normalize_uri_key(uri)
            if ":" in norm or "{" in norm or "%d" in norm or "%s" in norm:
                rx = _uri_to_regex(uri)
                if rx is not None:
                    self.pattern_map.append((rx, name))
            else:
                # Keep the first (primary) route when services.xml maps multiple
                # aliases to the same URI (e.g. content_updates/latest.xml).
                self.exact_map.setdefault(norm, name)
            count += 1
        self.loaded_count = count
        return count

    def resolve(self, raw_path):
        norm = _normalize_uri_key(raw_path)
        if not norm:
            return None

        # 1. Exact match from frontend/services.xml
        if norm in self.exact_map:
            return self.exact_map[norm]

        # 2. Pattern match from frontend/services.xml
        for rx, name in self.pattern_map:
            if rx.match(norm):
                return name

        # 2b. WWS telemetry endpoint: /games/<uuid>/telemetry
        segments = [s for s in norm.split("/") if s]
        if len(segments) >= 3 and segments[0] == "games" and segments[-1] == "telemetry":
            return "wws.telemetry"

        # 3. Direct dotted name (e.g. /mlb_login.login or /api/v1/arena_team.view.xml)
        for seg in reversed(segments):
            if seg in self.known_routes or ROUTE_NAME.match(seg):
                return seg

        # 4. Pair of trailing segments as group.action (handling Rails pluralized controllers)
        if len(segments) >= 2:
            raw_group, raw_action = segments[-2], segments[-1]
            sing_group = _singularize(raw_group)
            alias_action = ACTION_ALIASES.get(raw_action, raw_action)
            candidates = (
                f"{raw_group}.{raw_action}",
                f"{sing_group}.{raw_action}",
                f"{raw_group}.{alias_action}",
                f"{sing_group}.{alias_action}",
            )
            for cand in candidates:
                if cand in self.known_routes:
                    return cand
            # Also try stripping an API prefix like /games/mlb16/arena_team/view
            if len(segments) >= 3:
                p_group, p_action = segments[-3], segments[-2]
                p_sing = _singularize(p_group)
                for cand in (f"{p_group}.{p_action}", f"{p_sing}.{p_action}"):
                    if cand in self.known_routes:
                        return cand
            return f"{sing_group}.{alias_action}"

        return None
