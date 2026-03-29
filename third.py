#!/usr/bin/env python3
"""
BlindNav — Headless Raspberry Pi Navigation Assistant
Fixed destination: Painavu, Idukki District, Kerala

Hardware:
  - GPS: NEO-7M on /dev/serial0
  - GSM: SIM800 on /dev/ttyUSB0 (for internet via PPP)
  - TTS: pyttsx3 (espeak backend)

Port of Flask + JavaScript system — logic-identical.
"""

import time
import math
import threading
import logging
import traceback
import serial
import pynmea2
import pyttsx3
import requests

logging.basicConfig(
    level=logging.DEBUG,
    format="[%(asctime)s] %(levelname)s %(message)s",
    datefmt="%H:%M:%S"
)
log = logging.getLogger("BlindNav")

# ══════════════════════════════════════════════════════════════════════
#  FIXED DESTINATION
# ══════════════════════════════════════════════════════════════════════
PAINAVU_LAT = 9.853500
PAINAVU_LNG = 76.947520
PAINAVU_NAME = "Painavu, Idukki District, Kerala"

# ══════════════════════════════════════════════════════════════════════
#  CONFIG  (identical to Flask backend)
# ══════════════════════════════════════════════════════════════════════
STEP_LENGTH = 0.65
OSRM_BASE = "https://router.project-osrm.org"
NOMINATIM = "https://nominatim.openstreetmap.org"
ORS_BASE = "https://api.openrouteservice.org/v2"
ORS_API_KEY = "5b3ce3597851110001cf6248"
HEADERS = {
    "User-Agent": "BlindNav/1.0 (accessibility-project; contact@blindnav.org)",
    "Accept": "application/json"
}
TIMEOUT = 20

# Hardware config
GPS_PORT = "/dev/serial0"
GPS_BAUD = 9600
GSM_PORT = "/dev/ttyUSB0"
GSM_BAUD = 115200


# ══════════════════════════════════════════════════════════════════════
#  HELPERS  (identical to Flask backend)
# ══════════════════════════════════════════════════════════════════════

def steps(meters):
    return max(1, round(meters / STEP_LENGTH))


def steps_text(meters):
    s = steps(meters)
    if s <= 3:
        return "a few steps"
    rounded = round(s / 5) * 5 or 5
    return f"about {rounded} steps"


def metres_text(m):
    if m < 100:
        return f"{round(m)} metres"
    elif m < 1000:
        return f"{round(m / 10) * 10} metres"
    else:
        return f"{round(m / 1000, 1)} kilometres"


def haversine_distance(lat1, lon1, lat2, lon2):
    R = 6371000
    la1, lo1, la2, lo2 = map(math.radians, [lat1, lon1, lat2, lon2])
    dlat, dlon = la2 - la1, lo2 - lo1
    a = math.sin(dlat / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin(dlon / 2) ** 2
    return R * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


# JS-side haversine (identical formula, separate name for clarity in Nav engine)
def haversine(lat1, lon1, lat2, lon2):
    R = 6371000
    toR = math.pi / 180
    dLat = (lat2 - lat1) * toR
    dLon = (lon2 - lon1) * toR
    a = math.sin(dLat / 2) ** 2 + math.cos(lat1 * toR) * math.cos(lat2 * toR) * math.sin(dLon / 2) ** 2
    return R * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def direction_word(modifier):
    """Convert OSRM modifier to simple blind-friendly word."""
    if not modifier:
        return "forward"
    mod = modifier.lower().replace(" ", "")
    if mod == "straightahead":
        return "forward"
    elif "sharpleft" in mod or ("sharp" in mod and "left" in mod):
        return "sharply left"
    elif "sharpright" in mod or ("sharp" in mod and "right" in mod):
        return "sharply right"
    elif "slightleft" in mod or ("slight" in mod and "left" in mod):
        return "slightly left"
    elif "slightright" in mod or ("slight" in mod and "right" in mod):
        return "slightly right"
    elif "left" in mod:
        return "left"
    elif "right" in mod:
        return "right"
    elif "uturn" in mod:
        return "back around"
    else:
        return "forward"


def build_instruction(s):
    m = s.get("maneuver", {})
    mtype = m.get("type", "")
    mod = m.get("modifier", "")
    dist = s.get("distance", 0)
    road = s.get("name", "")
    st = steps_text(dist)
    mt = metres_text(dist)
    dw = direction_word(mod)

    if mtype == "depart":
        action = "Start walking forward"
    elif mtype == "arrive":
        if "left" in mod:
            return "You have arrived at Painavu, and the destination is on your left."
        elif "right" in mod:
            return "You have arrived at Painavu, and the destination is on your right."
        else:
            return "You have arrived at Painavu."
    elif mtype in ("turn", "end of road"):
        action = f"Turn {dw}"
    elif mtype in ("new name", "continue"):
        if "left" in mod:
            action = "Bear left"
        elif "right" in mod:
            action = "Bear right"
        else:
            action = "Continue straight"
    elif mtype == "fork":
        if "left" in mod:
            action = "Keep left at the fork"
        elif "right" in mod:
            action = "Keep right at the fork"
        else:
            action = "Continue at the fork"
    elif mtype in ("roundabout", "rotary"):
        ex = m.get("exit", "")
        action = f"Enter the roundabout and take exit {ex}" if ex else "Go through the roundabout"
    elif mtype == "notification":
        return ""
    else:
        action = f"Go {mod}" if mod else "Continue walking"

    road_part = f" onto {road}" if road else ""
    return f"{action}, and then walk {st} ({mt}){road_part}."


# ══════════════════════════════════════════════════════════════════════
#  ROUTING FUNCTIONS  (identical to Flask backend)
# ══════════════════════════════════════════════════════════════════════

def get_route_osrm(slat, slng):
    url = f"{OSRM_BASE}/route/v1/foot/{slng},{slat};{PAINAVU_LNG},{PAINAVU_LAT}"
    log.info(f"Trying OSRM: {url}")
    try:
        r = requests.get(url, params={"steps": "true", "geometries": "geojson", "overview": "full"},
                         headers=HEADERS, timeout=TIMEOUT)
        if r.status_code != 200:
            log.error(f"OSRM HTTP {r.status_code}: {r.text}")
            return None
        data = r.json()
        if data.get("code") != "Ok" or not data.get("routes"):
            log.error(f"OSRM error: {data.get('message', 'No route')}")
            return None
        log.info("✅ OSRM route found")
        return data["routes"][0]
    except Exception as e:
        log.error(f"OSRM failed: {e}")
        return None


def get_route_ors(slat, slng):
    url = f"{ORS_BASE}/directions/foot-walking"
    log.info(f"Trying ORS: {url}")
    try:
        body = {
            "coordinates": [[slng, slat], [PAINAVU_LNG, PAINAVU_LAT]],
            "elevation": False,
            "instructions": True,
            "geometry": True
        }
        headers = dict(HEADERS)
        headers["Authorization"] = ORS_API_KEY
        r = requests.post(url, json=body, headers=headers, timeout=TIMEOUT)
        if r.status_code != 200:
            log.error(f"ORS HTTP {r.status_code}: {r.text}")
            return None
        data = r.json()
        if not data.get("routes"):
            log.error("ORS returned no routes")
            return None
        log.info("✅ ORS route found")
        return data["routes"][0]
    except Exception as e:
        log.error(f"ORS failed: {e}")
        return None


def route_with_fallback(slat, slng):
    route = get_route_ors(slat, slng)
    if route:
        return route, "ORS"
    route = get_route_osrm(slat, slng)
    if route:
        return route, "OSRM"
    return None, None


# ══════════════════════════════════════════════════════════════════════
#  NAVIGATE / REROUTE  (identical to Flask /api/navigate, /api/reroute)
# ══════════════════════════════════════════════════════════════════════

def _build_nav_steps(steps_data):
    """Build nav step list from raw routing steps — identical to Flask navigate/reroute."""
    nav = []
    n = 0
    for idx, s in enumerate(steps_data):
        instr = build_instruction(s)
        if not instr:
            continue
        if s.get("distance", 0) < 2 and s.get("maneuver", {}).get("type") not in ("depart", "arrive"):
            continue
        n += 1

        maneuver = s.get("maneuver", {})
        location = maneuver.get("location", [None, None])
        mod = maneuver.get("modifier", "")

        # Pre-compute the turn direction for this step (what turn happens AT this point)
        turn_direction = direction_word(mod)
        mtype = maneuver.get("type", "")

        # Look ahead: after completing this step's walk, what's the next turn?
        next_turn_dir = None
        next_turn_type = None
        if idx + 1 < len(steps_data):
            next_m = steps_data[idx + 1].get("maneuver", {})
            next_turn_dir = direction_word(next_m.get("modifier", ""))
            next_turn_type = next_m.get("type", "")

        nav.append({
            "n": n,
            "action": instr,
            "distance": s.get("distance", 0),
            "step_count": steps(s.get("distance", 0)),
            "type": mtype,
            "modifier": mod,
            "turn_direction": turn_direction,
            "next_turn_direction": next_turn_dir,
            "next_turn_type": next_turn_type,
            "road": s.get("name", ""),
            "lat": location[1] if len(location) >= 2 else None,
            "lng": location[0] if len(location) >= 2 else None
        })
    return nav


def api_navigate(slat, slng):
    """Identical to Flask /api/navigate — returns dict."""
    if slat is None or slng is None:
        return {"success": False, "error": "No GPS coordinates provided"}

    log.info(f"Route request: ({slat},{slng}) -> Painavu ({PAINAVU_LAT},{PAINAVU_LNG})")

    try:
        route, provider = route_with_fallback(slat, slng)

        if not route:
            return {"success": False,
                    "error": "No walking route found to Painavu. Check your location and destination."}

        if provider == "ORS":
            total_m = route.get("distance", 0)
            total_s = route.get("duration", 0)
            steps_data = route.get("steps", [])
            geometry = route.get("geometry")
        else:
            total_m = route.get("distance", 0)
            total_s = route.get("duration", 0)
            steps_data = []
            if "legs" in route:
                for leg in route["legs"]:
                    steps_data.extend(leg.get("steps", []))
            geometry = route.get("geometry")

        total_st = steps(total_m)
        mins = max(1, round(total_s / 60))
        hours = mins // 60
        rmins = mins % 60

        if hours > 0:
            time_str = f"{hours} hour{'s' if hours > 1 else ''} and {rmins} minute{'s' if rmins != 1 else ''}"
        else:
            time_str = f"{mins} minute{'s' if mins != 1 else ''}"

        nav = _build_nav_steps(steps_data)

        summary = (f"Route to Painavu found. "
                   f"Total distance is {metres_text(total_m)}, "
                   f"and that is roughly {total_st} steps, "
                   f"and estimated walking time is {time_str}. "
                   f"There are {len(nav)} direction steps.")

        log.info(f"✅ Route: {total_m:.0f}m, {len(nav)} steps via {provider}")

        return {"success": True, "summary": summary,
                "total_distance": round(total_m, 1),
                "total_duration": round(total_s),
                "total_steps": total_st,
                "nav_steps": nav,
                "geometry": geometry,
                "provider": provider}

    except requests.exceptions.Timeout:
        return {"success": False, "error": "Routing service timed out. Try again."}
    except requests.exceptions.ConnectionError:
        return {"success": False, "error": "Cannot connect to routing service."}
    except Exception as e:
        log.error(f"Navigate error: {traceback.format_exc()}")
        return {"success": False, "error": f"Server error: {str(e)}"}


def api_reroute(slat, slng):
    """Identical to Flask /api/reroute — returns dict."""
    if slat is None or slng is None:
        return {"success": False, "error": "No GPS coordinates provided"}

    log.info(f"REROUTE request from ({slat},{slng})")

    try:
        route, provider = route_with_fallback(slat, slng)
        if not route:
            return {"success": False, "error": "Cannot find a new route from your position."}

        if provider == "ORS":
            total_m = route.get("distance", 0)
            total_s = route.get("duration", 0)
            steps_data = route.get("steps", [])
            geometry = route.get("geometry")
        else:
            total_m = route.get("distance", 0)
            total_s = route.get("duration", 0)
            steps_data = []
            if "legs" in route:
                for leg in route["legs"]:
                    steps_data.extend(leg.get("steps", []))
            geometry = route.get("geometry")

        total_st = steps(total_m)

        nav = _build_nav_steps(steps_data)

        return {"success": True,
                "total_distance": round(total_m, 1),
                "total_duration": round(total_s),
                "total_steps": total_st,
                "nav_steps": nav,
                "geometry": geometry,
                "provider": provider,
                "rerouted": True}

    except Exception as e:
        log.error(f"Reroute error: {traceback.format_exc()}")
        return {"success": False, "error": f"Reroute failed: {str(e)}"}


def api_locate(lat, lng):
    """Identical to Flask /api/locate — returns dict."""
    if lat is None or lng is None:
        return {"success": False, "error": "No GPS coordinates provided"}
    log.info(f"Reverse geocoding: {lat}, {lng}")
    try:
        r = requests.get(
            f"{NOMINATIM}/reverse",
            params={"lat": lat, "lon": lng, "format": "json", "addressdetails": 1, "zoom": 18},
            headers=HEADERS, timeout=TIMEOUT
        )
        if r.status_code != 200:
            return {"success": False, "error": f"Geocoding service returned status {r.status_code}"}
        data = r.json()
        a = data.get("address", {})
        parts = []
        for k in ("house_number", "road", "suburb", "village", "town", "city", "county", "state"):
            v = a.get(k)
            if v:
                parts.append(v)
        spoken = ", ".join(parts) or data.get("display_name", "Unknown location")
        dist = haversine_distance(lat, lng, PAINAVU_LAT, PAINAVU_LNG)
        return {"success": True, "spoken": spoken, "full": data.get("display_name", ""),
                "dist_to_painavu": round(dist), "lat": lat, "lng": lng}
    except requests.exceptions.Timeout:
        return {"success": False, "error": "Geocoding service timed out. Try again."}
    except requests.exceptions.ConnectionError:
        return {"success": False, "error": "Cannot connect to geocoding service."}
    except Exception as e:
        log.error(f"Locate error: {traceback.format_exc()}")
        return {"success": False, "error": f"Server error: {str(e)}"}


# ══════════════════════════════════════════════════════════════════════
#  POLYLINE UTILITIES  (identical to JS)
# ══════════════════════════════════════════════════════════════════════

def decode_polyline(encoded):
    """Identical to JS decodePolyline."""
    inv = 1e-5
    decoded = []
    previous = [0, 0]
    i = 0
    while i < len(encoded):
        ll = [0, 0]
        for j in range(2):
            shift = 0
            result = 0
            while True:
                byte = ord(encoded[i]) - 63
                i += 1
                result |= (byte & 0x1f) << shift
                shift += 5
                if byte < 0x20:
                    break
            ll[j] = previous[j] + (~(result >> 1) if (result & 1) else (result >> 1))
            previous[j] = ll[j]
        decoded.append([ll[0] * inv, ll[1] * inv])
    return decoded


def find_closest_point_on_polyline(lat, lng, polyline):
    """Identical to JS findClosestPointOnPolyline."""
    closest = None
    min_dist = float('inf')
    closest_segment_index = -1
    for i in range(len(polyline) - 1):
        p1 = polyline[i]
        p2 = polyline[i + 1]
        proj = project_point_on_segment(lat, lng, p1[0], p1[1], p2[0], p2[1])
        if proj["distance"] < min_dist:
            min_dist = proj["distance"]
            closest = proj["point"]
            closest_segment_index = i
    return {"point": closest, "distance": min_dist, "segmentIndex": closest_segment_index}


def project_point_on_segment(px, py, x1, y1, x2, y2):
    """Identical to JS projectPointOnSegment."""
    dx = x2 - x1
    dy = y2 - y1
    len_sq = dx * dx + dy * dy
    if len_sq == 0:
        t = 0
    else:
        t = max(0, min(1, ((px - x1) * dx + (py - y1) * dy) / len_sq))
    projx = x1 + t * dx
    projy = y1 + t * dy
    dist = haversine(px, py, projx, projy)
    return {"point": [projx, projy], "distance": dist, "t": t}


# ══════════════════════════════════════════════════════════════════════
#  VOICE ENGINE  (port of JS Voice object → pyttsx3)
# ══════════════════════════════════════════════════════════════════════

class VoiceEngine:
    def __init__(self):
        self.lastSpoken = ""
        self.lastSpokeAt = 0.0
        self.queue = []
        self.speaking = False
        self.minGap = 1500          # min ms between announcements
        self.duplicateWindow = 8000  # don't repeat same text within 8s
        self._lock = threading.Lock()
        self._engine = None
        self._init_engine()

    def _init_engine(self):
        try:
            self._engine = pyttsx3.init()
            self._engine.setProperty('rate', 140)   # ~0.88 of default 150-160
            self._engine.setProperty('volume', 1.0)
            # Try to set English voice
            voices = self._engine.getProperty('voices')
            for v in voices:
                if 'en' in v.id.lower() or 'english' in v.name.lower():
                    self._engine.setProperty('voice', v.id)
                    break
            log.info("✅ TTS engine initialized")
        except Exception as e:
            log.error(f"TTS init failed: {e}")
            self._engine = None

    def speak(self, text, priority=None):
        """Identical logic to JS Voice.speak."""
        if priority is None:
            priority = "normal"
        now = time.time() * 1000  # ms

        # Anti-repeat: skip if same text was said recently
        if priority != "urgent" and text == self.lastSpoken and (now - self.lastSpokeAt) < self.duplicateWindow:
            log.debug(f"[Voice] SKIP duplicate: {text[:60]}")
            return

        # Idle announcements only fire if nothing said for 20s+
        if priority == "idle" and (now - self.lastSpokeAt) < 20000:
            log.debug(f"[Voice] SKIP idle (recent speech): {text[:60]}")
            return

        # Cancel current speech for urgent, queue for normal
        if priority == "urgent":
            if self._engine:
                try:
                    self._engine.stop()
                except:
                    pass
            self.queue = []

        self._say(text)

    def _say(self, text):
        if not self._engine:
            log.warning(f"[Voice] NO ENGINE — would say: {text}")
            return

        log.info(f"[Voice] 🔊 {text}")

        self.speaking = True
        try:
            self._engine.say(text)
            self._engine.runAndWait()
        except Exception as e:
            log.error(f"[Voice] TTS error: {e}")
            # Re-init engine on failure
            self._init_engine()

        self.speaking = False
        self.lastSpoken = text
        self.lastSpokeAt = time.time() * 1000

    def stop(self):
        if self._engine:
            try:
                self._engine.stop()
            except:
                pass
        self.speaking = False
        self.queue = []


# ══════════════════════════════════════════════════════════════════════
#  GPS READER  (NEO-7M via /dev/serial0 + pynmea2)
# ══════════════════════════════════════════════════════════════════════

class GPSReader:
    def __init__(self, port=GPS_PORT, baud=GPS_BAUD):
        self.port = port
        self.baud = baud
        self._serial = None
        self._running = False
        self._thread = None
        self._lock = threading.Lock()
        self.lat = None
        self.lng = None
        self.accuracy = 999.0  # estimated from HDOP
        self._callback = None
        self.initialized = False
        self.retry_count = 0
        self.MAX_GPS_RETRIES = 5

    def set_callback(self, cb):
        """Set callback: cb(lat, lng, accuracy)"""
        self._callback = cb

    def start(self):
        if self._running:
            return
        try:
            self._serial = serial.Serial(self.port, self.baud, timeout=1)
            self._running = True
            self._thread = threading.Thread(target=self._read_loop, daemon=True)
            self._thread.start()
            log.info(f"✅ GPS reader started on {self.port}")
        except Exception as e:
            log.error(f"GPS serial open failed: {e}")
            self.retry_count += 1
            if self.retry_count < self.MAX_GPS_RETRIES:
                delay = min(2.0 * self.retry_count, 10.0)
                log.info(f"GPS retry in {delay}s...")
                threading.Timer(delay, self.start).start()

    def stop(self):
        self._running = False
        if self._serial and self._serial.is_open:
            try:
                self._serial.close()
            except:
                pass

    def _read_loop(self):
        while self._running:
            try:
                if not self._serial or not self._serial.is_open:
                    time.sleep(1)
                    continue
                raw = self._serial.readline()
                if not raw:
                    continue
                try:
                    line = raw.decode('ascii', errors='replace').strip()
                except:
                    continue
                if not line.startswith('$'):
                    continue
                try:
                    msg = pynmea2.parse(line)
                except pynmea2.ParseError:
                    continue

                if isinstance(msg, (pynmea2.GGA,)):
                    if msg.latitude and msg.longitude:
                        # Estimate accuracy from HDOP (rough: accuracy ≈ HDOP * 5m)
                        hdop = 99.0
                        try:
                            hdop = float(msg.horizontal_dil) if msg.horizontal_dil else 99.0
                        except:
                            pass
                        accuracy = hdop * 5.0

                        new_lat = msg.latitude
                        new_lng = msg.longitude

                        self.retry_count = 0

                        # Mirror JS: only accept if accuracy <= 100
                        if accuracy <= 100:
                            with self._lock:
                                self.lat = new_lat
                                self.lng = new_lng
                                self.accuracy = accuracy

                            if not self.initialized:
                                self.initialized = True
                                log.info(f"📍 GPS fix: {new_lat:.5f}, {new_lng:.5f} (±{accuracy:.0f}m)")

                            if self._callback:
                                self._callback(new_lat, new_lng, accuracy)

                elif isinstance(msg, (pynmea2.RMC,)):
                    if msg.status == 'A' and msg.latitude and msg.longitude:
                        new_lat = msg.latitude
                        new_lng = msg.longitude
                        accuracy = 15.0  # RMC doesn't give HDOP, assume reasonable

                        self.retry_count = 0

                        if accuracy <= 100:
                            with self._lock:
                                self.lat = new_lat
                                self.lng = new_lng
                                self.accuracy = accuracy

                            if not self.initialized:
                                self.initialized = True
                                log.info(f"📍 GPS fix (RMC): {new_lat:.5f}, {new_lng:.5f}")

                            if self._callback:
                                self._callback(new_lat, new_lng, accuracy)

            except serial.SerialException as e:
                log.error(f"GPS serial error: {e}")
                self._running = False
                self.retry_count += 1
                if self.retry_count < self.MAX_GPS_RETRIES:
                    delay = min(2.0 * self.retry_count, 10.0)
                    threading.Timer(delay, self.start).start()
                break
            except Exception as e:
                log.error(f"GPS read error: {e}")
                time.sleep(0.5)


# ══════════════════════════════════════════════════════════════════════
#  GSM MODULE  (SIM800 — internet connectivity via AT commands)
# ══════════════════════════════════════════════════════════════════════

class GSMModule:
    def __init__(self, port=GSM_PORT, baud=GSM_BAUD):
        self.port = port
        self.baud = baud
        self._serial = None

    def init(self):
        try:
            self._serial = serial.Serial(self.port, self.baud, timeout=2)
            time.sleep(1)
            self._send("AT")
            self._send("AT+CPIN?")
            self._send("AT+CREG?")
            self._send("AT+CGATT=1")
            self._send('AT+CSTT="internet"')  # APN — adjust for your carrier
            self._send("AT+CIICR")
            time.sleep(3)
            resp = self._send("AT+CIFSR")
            log.info(f"✅ GSM initialized, IP: {resp}")
            return True
        except Exception as e:
            log.error(f"GSM init failed: {e}")
            return False

    def _send(self, cmd, wait=1):
        if not self._serial:
            return ""
        try:
            self._serial.write((cmd + "\r\n").encode())
            time.sleep(wait)
            resp = self._serial.read(self._serial.in_waiting or 128).decode('ascii', errors='replace')
            log.debug(f"GSM [{cmd}] -> {resp.strip()}")
            return resp
        except Exception as e:
            log.error(f"GSM send error: {e}")
            return ""

    def check_signal(self):
        resp = self._send("AT+CSQ")
        return resp

    def close(self):
        if self._serial and self._serial.is_open:
            try:
                self._serial.close()
            except:
                pass


# ══════════════════════════════════════════════════════════════════════
#  LIVE NAVIGATION ENGINE  (exact port of JS Nav object)
# ══════════════════════════════════════════════════════════════════════

class NavigationEngine:
    def __init__(self, voice):
        self.voice = voice  # VoiceEngine instance

        # ── Global state (mirrors JS globals) ──
        self.curLat = None
        self.curLng = None
        self.navData = []        # list of nav step dicts
        self.curStep = -1
        self.navigating = False

        # ── Nav object state (mirrors JS Nav) ──
        self.active = False
        self.polyline = None       # [[lat,lng], ...] decoded route
        self.lastPos = None        # {"lat":, "lng":}
        self.totalWalked = 0       # metres walked total
        self.segmentWalked = 0     # metres walked on current segment (step)
        self.segmentDistance = 0   # total metres for current segment
        self.segmentStepCount = 0  # total steps for current segment
        self.stepsOnSegment = 0    # steps walked on current segment
        self.stepLength = 0.65

        # Announcement state
        self.announced = {
            "postTurn": False,
            "reminder20": False,
            "reminder10": False,
            "reminder3": False,
            "periodicAt": 0,
            "offRouteAt": 0,
            "rerouteAt": 0,
            "arrivalWarned": False
        }

        self._loop_thread = None
        self._loop_running = False

    def resetAnnouncementFlags(self):
        self.announced = {
            "postTurn": False,
            "reminder20": False,
            "reminder10": False,
            "reminder3": False,
            "periodicAt": 0,
            "offRouteAt": 0,
            "rerouteAt": 0,
            "arrivalWarned": False
        }

    # ── Core lifecycle ──

    def start(self, route_data):
        """Identical to JS Nav.start."""
        self.active = True
        self.lastPos = {"lat": self.curLat, "lng": self.curLng}
        self.totalWalked = 0
        self.segmentWalked = 0
        self.stepsOnSegment = 0
        self.resetAnnouncementFlags()

        # Decode polyline
        geometry = route_data.get("geometry")
        if geometry:
            if isinstance(geometry, str):
                self.polyline = decode_polyline(geometry)
            elif isinstance(geometry, dict) and geometry.get("coordinates"):
                self.polyline = [[c[1], c[0]] for c in geometry["coordinates"]]
            log.info(f"✅ Route polyline: {len(self.polyline) if self.polyline else 0} points")

        # Init current segment info
        if self.curStep >= 0 and self.curStep < len(self.navData):
            self.segmentDistance = self.navData[self.curStep].get("distance", 0)
            self.segmentStepCount = round(self.segmentDistance / self.stepLength)

        # Start the announcement loop (2-second interval, identical to JS setInterval 2000)
        self._loop_running = True
        self._loop_thread = threading.Thread(target=self._loop, daemon=True)
        self._loop_thread.start()

    def stop(self):
        """Identical to JS Nav.stop."""
        self.active = False
        self._loop_running = False

    def _loop(self):
        """2-second tick loop — identical to JS setInterval(()=>this._tick(), 2000)."""
        while self._loop_running and self.active:
            self._tick()
            time.sleep(2)

    # ── Called on every GPS update ──

    def onGPS(self, lat, lng, accuracy):
        """Identical to JS Nav.onGPS."""
        if not self.active or not self.lastPos:
            return

        moved = haversine(self.lastPos["lat"], self.lastPos["lng"], lat, lng)

        # Noise filter: ignore tiny movements
        if moved < 2:
            return

        # Update walked distances
        self.totalWalked += moved
        self.segmentWalked += moved
        self.stepsOnSegment = round(self.segmentWalked / self.stepLength)
        self.lastPos = {"lat": lat, "lng": lng}

        # Check off-route
        self._checkOffRoute(lat, lng)

        # Check if we've reached the next maneuver point
        self._checkStepCompletion(lat, lng)

    # ── 2-second tick: announcement logic ──

    def _tick(self):
        """Identical to JS Nav._tick."""
        if not self.active or self.curStep < 0 or self.curStep >= len(self.navData):
            return

        step = self.navData[self.curStep]
        remaining = max(0, self.segmentDistance - self.segmentWalked)
        remainingSteps = round(remaining / self.stepLength)
        nextDir = step.get("next_turn_direction") or "forward"
        nextType = step.get("next_turn_type") or ""
        isLastStep = (self.curStep >= len(self.navData) - 1)

        # ── 1. POST-TURN announcement (once, right after advancing) ──
        if not self.announced["postTurn"]:
            self.announced["postTurn"] = True
            self._announcePostTurn(step, remainingSteps, nextDir, nextType, isLastStep)
            return  # Don't stack announcements

        # If this is the last step (arrive), check arrival
        if isLastStep or step.get("type") == "arrive":
            if not self.announced["arrivalWarned"] and remaining < 20:
                self.announced["arrivalWarned"] = True
                self.voice.speak("You are very close to Painavu, and your destination is just ahead.", "urgent")
            return

        # Detect difficult turn
        ntd = step.get("next_turn_direction") or ""
        ntt = step.get("next_turn_type") or ""
        isHardTurn = (
            "sharp" in ntd or
            "back" in ntd or
            ntt == "uturn" or
            ntd == "sharply left" or
            ntd == "sharply right" or
            ntd == "back around"
        )

        # ── EARLY WARNING for hard turns (~20 steps) ──
        if isHardTurn and not self.announced["reminder20"] and remainingSteps <= 22 and remainingSteps > 12:
            self.announced["reminder20"] = True
            turnWord = self._turnPhrase(nextDir, nextType)
            self.voice.speak("Attention, in about 20 steps, " + turnWord + ".", "normal")
            return

        # ── 2. PRE-TURN reminder at ~10 steps ──
        if not self.announced["reminder10"] and remainingSteps <= 12 and remainingSteps > 5:
            self.announced["reminder10"] = True
            turnWord = self._turnPhrase(nextDir, nextType)
            self.voice.speak("Heads up, in about 10 steps, " + turnWord + ".", "normal")
            return

        # ── 3. URGENT reminder at ~3 steps ──
        if not self.announced["reminder3"] and remainingSteps <= 4 and remainingSteps >= 1:
            self.announced["reminder3"] = True
            turnWord = self._turnPhrase(nextDir, nextType)
            self.voice.speak(turnWord + ", now.", "urgent")
            return

        # ── 4. PERIODIC update on long straights (every ~30 steps, idle priority) ──
        if self.segmentStepCount > 40 and remainingSteps > 15:
            periodicInterval = 30  # announce every 30 steps
            currentBucket = self.stepsOnSegment // periodicInterval
            if currentBucket > self.announced["periodicAt"] and currentBucket > 0:
                self.announced["periodicAt"] = currentBucket
                turnWord = self._turnPhrase(nextDir, nextType)
                self.voice.speak("Continue straight, and " + str(remainingSteps) + " steps until " + turnWord + ".", "idle")

    # ── Build a natural phrase like "turn left" or "keep right at the fork" ──

    def _turnPhrase(self, direction, type_):
        """Identical to JS Nav._turnPhrase."""
        if not type_ or type_ == "arrive":
            return "you will arrive at your destination"
        if type_ == "fork":
            if "left" in direction:
                return "keep left at the fork"
            if "right" in direction:
                return "keep right at the fork"
            return "continue at the fork"
        if type_ in ("roundabout", "rotary"):
            return "enter the roundabout"
        if type_ == "depart":
            return "start walking"
        if direction == "forward":
            return "continue straight"
        return "turn " + direction

    # ── Announcement right after completing a step (turning) ──

    def _announcePostTurn(self, step, remainingSteps, nextDir, nextType, isLastStep):
        """Identical to JS Nav._announcePostTurn."""
        type_ = step.get("type", "")
        dir_ = step.get("turn_direction") or "forward"
        road = step.get("road") or ""

        phrase = ""

        if type_ == "depart":
            # First step
            if isLastStep:
                phrase = "Start walking forward, and you will arrive at Painavu in about " + str(remainingSteps) + " steps."
            else:
                nextTurn = self._turnPhrase(nextDir, nextType)
                phrase = "Start walking forward for " + str(remainingSteps) + " steps"
                if road:
                    phrase += " along " + road
                phrase += ", and then " + nextTurn + "."
        elif type_ == "arrive":
            phrase = "Congratulations! You have arrived at Painavu."
            self.voice.speak(phrase, "urgent")
            # Schedule stop after 5 seconds
            threading.Timer(5.0, self._stop_nav).start()
            return
        else:
            # A turn / fork / bear — describe what just happened and what's next
            if type_ == "fork":
                if "left" in dir_:
                    turnDesc = "You kept left at the fork"
                elif "right" in dir_:
                    turnDesc = "You kept right at the fork"
                else:
                    turnDesc = "You continued at the fork"
            elif dir_ == "forward":
                turnDesc = "You are continuing straight"
            else:
                turnDesc = "You turned " + dir_

            if isLastStep:
                phrase = turnDesc + ", and now walk " + str(remainingSteps) + " steps to arrive at Painavu."
            else:
                nextTurn = self._turnPhrase(nextDir, nextType)
                phrase = turnDesc + ", and now walk " + str(remainingSteps) + " steps"
                if road:
                    phrase += " on " + road
                phrase += ", and then " + nextTurn + "."

        self.voice.speak(phrase, "urgent")

    # ── Check if user has reached or passed the next maneuver ──

    def _checkStepCompletion(self, lat, lng):
        """Identical to JS Nav._checkStepCompletion."""
        if self.curStep < 0 or self.curStep >= len(self.navData):
            return

        step = self.navData[self.curStep]
        remaining = max(0, self.segmentDistance - self.segmentWalked)

        # Method 1: walked the full distance for this segment
        if remaining <= 3 and self.segmentWalked > 5:
            log.info("[Nav] Segment distance completed — advancing")
            self._advance()
            return

        # Method 2: proximity to next step's maneuver point
        if self.curStep + 1 < len(self.navData):
            next_ = self.navData[self.curStep + 1]
            if next_.get("lat") and next_.get("lng"):
                distToNext = haversine(lat, lng, next_["lat"], next_["lng"])
                if distToNext < 12:
                    log.info(f"[Nav] Close to next maneuver point ({distToNext:.1f}m) — advancing")
                    self._advance()
                    return

        # Method 3: polyline segment tracking
        if self.polyline and len(self.polyline) > 2:
            if self.curStep + 1 < len(self.navData):
                nextStep = self.navData[self.curStep + 1]
                if nextStep and nextStep.get("lat") and nextStep.get("lng"):
                    closestUser = find_closest_point_on_polyline(lat, lng, self.polyline)
                    closestNext = find_closest_point_on_polyline(nextStep["lat"], nextStep["lng"], self.polyline)
                    if closestUser["segmentIndex"] >= closestNext["segmentIndex"] and closestNext["segmentIndex"] > 0:
                        log.info("[Nav] Passed next maneuver on polyline — advancing")
                        self._advance()
                        return

    def _advance(self):
        """Identical to JS Nav._advance."""
        if self.curStep >= len(self.navData) - 1:
            # Final arrival
            self.voice.speak("Congratulations! You have arrived at Painavu, and your journey is complete.", "urgent")
            threading.Timer(5.0, self._stop_nav).start()
            return

        self.curStep += 1
        step = self.navData[self.curStep]
        self.segmentWalked = 0
        self.stepsOnSegment = 0
        self.segmentDistance = step.get("distance", 0)
        self.segmentStepCount = round(self.segmentDistance / self.stepLength)
        self.resetAnnouncementFlags()

        log.info(f"[Nav] Advanced to step {self.curStep + 1} of {len(self.navData)}")

    # ── Check if user wandered off route ──

    def _checkOffRoute(self, lat, lng):
        """Identical to JS Nav._checkOffRoute."""
        if not self.polyline or len(self.polyline) < 2:
            return

        closest = find_closest_point_on_polyline(lat, lng, self.polyline)
        offDist = closest["distance"]
        now = time.time() * 1000  # ms

        if offDist > 30 and offDist <= 60:
            # Mild off-route: warn every 15s
            if (now - self.announced["offRouteAt"]) > 15000:
                self.announced["offRouteAt"] = now
                self.voice.speak("You seem to be drifting off the route. Try to move back towards the path.", "normal")
        elif offDist > 60:
            # Severe off-route: reroute every 30s
            if (now - self.announced["rerouteAt"]) > 30000:
                self.announced["rerouteAt"] = now
                self.voice.speak("You are off the route. Recalculating a new route from your current position.", "urgent")
                self._reroute(lat, lng)

    def _reroute(self, lat, lng):
        """Identical to JS Nav._reroute."""
        log.info(f"[Nav] Requesting reroute from {lat}, {lng}")
        try:
            d = api_reroute(lat, lng)
            if not d.get("success"):
                self.voice.speak("Could not find a new route. Please try to retrace your steps.", "urgent")
                return

            # Replace nav data
            self.navData = d["nav_steps"]
            self.curStep = 0

            # Update polyline
            geometry = d.get("geometry")
            if geometry:
                if isinstance(geometry, str):
                    self.polyline = decode_polyline(geometry)
                elif isinstance(geometry, dict) and geometry.get("coordinates"):
                    self.polyline = [[c[1], c[0]] for c in geometry["coordinates"]]

            self.segmentWalked = 0
            self.stepsOnSegment = 0
            self.segmentDistance = self.navData[0].get("distance", 0) if self.navData else 0
            self.segmentStepCount = round(self.segmentDistance / self.stepLength)
            self.resetAnnouncementFlags()

            totalSteps = d.get("total_steps", 0)
            self.voice.speak("New route found. There are " + str(len(self.navData)) + " steps, and about " + str(totalSteps) + " walking steps to Painavu.", "urgent")

        except Exception as e:
            log.error(f"[Nav] Reroute failed: {e}")
            self.voice.speak("Reroute failed. Please continue in the general direction, and try again shortly.", "urgent")

    def _stop_nav(self):
        """Called to stop navigation (e.g. after arrival)."""
        self.stop_navigation()

    # ── High-level start/stop navigation ──

    def start_navigation(self):
        """Identical to JS startNav."""
        if self.curLat is None:
            self.voice.speak("Cannot navigate. GPS position not available.", "urgent")
            return

        self.voice.speak("Calculating walking route to Painavu.", "normal")

        d = api_navigate(self.curLat, self.curLng)

        if not d.get("success"):
            self.voice.speak("Route failed. " + (d.get("error") or ""), "urgent")
            return

        self.navData = d["nav_steps"]
        self.curStep = 0
        self.navigating = True

        # Log steps
        log.info(f"Route: {len(self.navData)} steps")
        for s in self.navData:
            log.info(f"  Step {s['n']}: {s['action']} ({s['distance']:.0f}m)")

        # Start live navigation
        self.start({
            "geometry": d.get("geometry"),
            "nav_steps": d["nav_steps"],
            "total_distance": d.get("total_distance")
        })

        # Speak summary, then first instruction comes from _tick() postTurn
        summary = d.get("summary", "")
        self.voice.speak(summary + " And now, live navigation has started. You will receive automatic voice directions as you walk.", "urgent")

    def stop_navigation(self):
        """Identical to JS stopNav."""
        self.navigating = False
        self.curStep = -1
        self.navData = []
        self.stop()
        self.voice.stop()
        self.voice.speak("Navigation stopped.", "urgent")

    def repeat_step(self):
        """Identical to JS repeatStep."""
        if not self.navigating or self.curStep < 0:
            return

        if self.active:
            # Re-announce current position context
            step = self.navData[self.curStep]
            remaining = max(0, (step.get("distance", 0)) - self.segmentWalked)
            remainingSteps = round(remaining / self.stepLength)
            nextDir = step.get("next_turn_direction") or "forward"
            nextType = step.get("next_turn_type") or ""
            turnPhrase = self._turnPhrase(nextDir, nextType)

            if remainingSteps > 0:
                self.voice.speak("You are on step " + str(self.curStep + 1) + " of " + str(len(self.navData)) +
                    ", and there are " + str(remainingSteps) + " steps until " + turnPhrase + ".", "urgent")
            else:
                self.voice.speak("You are approaching the next turn. " + step["action"], "urgent")
        else:
            self.voice.speak("Step " + str(self.navData[self.curStep]["n"]) + ". " + self.navData[self.curStep]["action"], "urgent")

    def where_am_i(self):
        """Identical to JS whereAmI."""
        if self.curLat is None:
            self.voice.speak("GPS position not available. Please wait for GPS fix.", "urgent")
            return
        self.voice.speak("Getting your location.", "normal")

        d = api_locate(self.curLat, self.curLng)
        if d.get("success"):
            distKm = round(d["dist_to_painavu"] / 1000, 1)
            self.voice.speak("You are at " + d["spoken"] + ", and the distance to Painavu is " + str(distKm) + " kilometres.", "normal")
        else:
            self.voice.speak("Location lookup failed.", "normal")


# ══════════════════════════════════════════════════════════════════════
#  MAIN APPLICATION
# ══════════════════════════════════════════════════════════════════════

class BlindNavApp:
    def __init__(self):
        self.voice = VoiceEngine()
        self.nav = NavigationEngine(self.voice)
        self.gps = GPSReader()
        self.gsm = GSMModule()
        self._running = False

    def _on_gps_update(self, lat, lng, accuracy):
        """GPS callback — mirrors JS startGPSTracking watchPosition callback."""
        # Mirror JS: only accept if accuracy <= 100 (already filtered in GPSReader)
        self.nav.curLat = lat
        self.nav.curLng = lng

        # Feed to Nav engine
        if self.nav.active:
            self.nav.onGPS(lat, lng, accuracy)

        log.debug(f"📍 GPS: {lat:.5f}, {lng:.5f} (±{accuracy:.0f}m)")

    def start(self):
        self._running = True
        log.info("=" * 60)
        log.info("  BLINDNAV — Raspberry Pi Navigation Assistant")
        log.info("  Destination: Painavu, Idukki District, Kerala")
        log.info("=" * 60)

        # Init GSM for internet
        log.info("Initializing GSM module...")
        gsm_ok = self.gsm.init()
        if not gsm_ok:
            log.warning("GSM init failed — assuming WiFi/Ethernet connectivity")

        # Init GPS
        log.info("Starting GPS reader...")
        self.gps.set_callback(self._on_gps_update)
        self.gps.start()

        # Welcome announcement (identical to JS setTimeout 2000)
        time.sleep(2)
        self.voice.speak(
            "Welcome to BlindNav. Your destination is Painavu, Idukki District, Kerala. "
            "The system will acquire your GPS position automatically. "
            "You will receive automatic step-by-step voice directions as you walk, "
            "including reminders before each turn, and alerts if you go off the route.",
            "urgent"
        )

        # Wait for GPS fix
        log.info("Waiting for GPS fix...")
        self.voice.speak("Acquiring GPS signal. Please wait.", "normal")

        gps_wait_start = time.time()
        while self._running and self.nav.curLat is None:
            time.sleep(1)
            elapsed = time.time() - gps_wait_start
            if elapsed > 60:
                self.voice.speak("Still waiting for GPS signal. Make sure you are outdoors with a clear view of the sky.", "normal")
                gps_wait_start = time.time()

        if not self._running:
            return

        self.voice.speak("Location found, and GPS is refining accuracy.", "normal")
        log.info(f"GPS fix obtained: {self.nav.curLat:.5f}, {self.nav.curLng:.5f}")

        # Auto-start navigation
        time.sleep(2)
        self.voice.speak("Starting navigation to Painavu.", "normal")
        self.nav.start_navigation()

        # Main loop — keep running, handle keyboard input
        self._main_loop()

    def _main_loop(self):
        """Main thread loop — keeps process alive and handles optional keyboard commands."""
        log.info("Navigation active. Press Ctrl+C to stop.")
        log.info("Commands: r=repeat, w=where am i, q=quit, s=stop nav, g=start nav")

        try:
            while self._running:
                # Non-blocking input check
                try:
                    import select
                    import sys
                    if select.select([sys.stdin], [], [], 1.0)[0]:
                        cmd = sys.stdin.readline().strip().lower()
                        if cmd == 'r':
                            self.nav.repeat_step()
                        elif cmd == 'w':
                            self.nav.where_am_i()
                        elif cmd == 'q':
                            self._running = False
                        elif cmd == 's':
                            if self.nav.navigating:
                                self.nav.stop_navigation()
                        elif cmd == 'g':
                            if not self.nav.navigating:
                                self.nav.start_navigation()
                except (ImportError, OSError):
                    # No stdin available (e.g. running as service)
                    time.sleep(1)

        except KeyboardInterrupt:
            log.info("Ctrl+C received")
        finally:
            self.shutdown()

    def shutdown(self):
        log.info("Shutting down BlindNav...")
        self._running = False
        if self.nav.navigating:
            self.nav.stop_navigation()
        self.gps.stop()
        self.gsm.close()
        self.voice.speak("BlindNav is shutting down. Goodbye.", "urgent")
        time.sleep(3)
        self.voice.stop()
        log.info("BlindNav stopped.")


# ══════════════════════════════════════════════════════════════════════
#  ENTRY POINT
# ══════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    app = BlindNavApp()
    app.start()