"""KP (Krishnamurti Paddhati) astrology engine for ABNTM.

Pure computation, no Streamlit. Astronomy comes from Skyfield (MIT licence) with
NASA JPL's DE421 ephemeris (public domain, valid 1900-2053). Everything installs
from pre-built wheels on Windows, macOS and Linux.

Provides:
  * sidereal planet positions (KP ayanamsa) with sign, nakshatra, star/sub/sub-sub lords
  * Placidus house cusps with the same lords, and KP house significators
  * KP ruling planets for a moment and place (KP day = sunrise to sunrise)
  * Vimshottari Dasha (Mahadasha / Antardasha / Pratyantardasha) from a natal Moon

Results are cross-checked against the Swiss Ephemeris in tests/test_kp_engine.py.
"""
from __future__ import annotations

import math
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np
from skyfield import almanac
from skyfield.api import Loader, wgs84
from skyfield.framelib import ecliptic_frame
from skyfield.nutationlib import iau2000a_radians, mean_obliquity

IST = ZoneInfo("Asia/Kolkata")
DATA_DIR = os.getenv("ABNTM_DATA_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data"))
EPHEMERIS_FILE = "de421.bsp"
EPHEMERIS_RANGE = (datetime(1900, 1, 1, tzinfo=timezone.utc), datetime(2053, 10, 1, tzinfo=timezone.utc))
VERSION = f"Skyfield + JPL {EPHEMERIS_FILE[:-4].upper()}"

# Mean ayanamsa at J2000.0 (TT). Precessed with the IAU 2006 general precession,
# which reproduces the Swiss Ephemeris values to < 0.01" over 1900-2053.
AYANAMSAS = {
    "KP (Krishnamurti)": 23.760240012072813,
    "Lahiri (Chitrapaksha)": 23.8570923254552,
}

# Vimshottari order and years, starting from Ketu (lord of Ashwini).
DASHA_ORDER = ["Ketu", "Venus", "Sun", "Moon", "Mars", "Rahu", "Jupiter", "Saturn", "Mercury"]
DASHA_YEARS = {"Ketu": 7, "Venus": 20, "Sun": 6, "Moon": 10, "Mars": 7,
               "Rahu": 18, "Jupiter": 16, "Saturn": 19, "Mercury": 17}
TOTAL_YEARS = 120
YEAR_LENGTHS = {"365.25 days (Julian)": 365.25, "365.2425 days (Gregorian)": 365.2425,
                "360 days (Savana)": 360.0}

SIGNS = ["Aries", "Taurus", "Gemini", "Cancer", "Leo", "Virgo",
         "Libra", "Scorpio", "Sagittarius", "Capricorn", "Aquarius", "Pisces"]
SIGN_LORDS = ["Mars", "Venus", "Mercury", "Moon", "Sun", "Mercury",
              "Venus", "Mars", "Jupiter", "Saturn", "Saturn", "Jupiter"]
NAKSHATRAS = ["Ashwini", "Bharani", "Krittika", "Rohini", "Mrigashira", "Ardra",
              "Punarvasu", "Pushya", "Ashlesha", "Magha", "Purva Phalguni", "Uttara Phalguni",
              "Hasta", "Chitra", "Swati", "Vishakha", "Anuradha", "Jyeshtha",
              "Mula", "Purva Ashadha", "Uttara Ashadha", "Shravana", "Dhanishta", "Shatabhisha",
              "Purva Bhadrapada", "Uttara Bhadrapada", "Revati"]
NAK_SPAN = 360 / 27  # 13°20'

# Day lords, Monday=0 as in datetime.weekday().
WEEKDAY_LORDS = ["Moon", "Mars", "Mercury", "Jupiter", "Venus", "Saturn", "Sun"]

PLANETS = [("Sun", "sun"), ("Moon", "moon"), ("Mars", "mars"), ("Mercury", "mercury"),
           ("Jupiter", "jupiter barycenter"), ("Venus", "venus"), ("Saturn", "saturn barycenter")]
PLANET_NAMES = [p for p, _ in PLANETS] + ["Rahu", "Ketu"]


@dataclass(frozen=True)
class Place:
    name: str
    lat: float
    lon: float


MUMBAI = Place("Mumbai", 18.9750, 72.8258)

# Bank Nifty reference chart as documented in the app.
BANK_NIFTY_CHART = datetime(2003, 9, 15, 9, 55, tzinfo=IST)


# ---------------------------------------------------------------------------
# Astronomy (Skyfield)
# ---------------------------------------------------------------------------

_SKY: dict = {}


def _sky():
    """Timescale and ephemeris, loaded once. Downloads DE421 (17 MB) on first use."""
    if not _SKY:
        os.makedirs(DATA_DIR, exist_ok=True)
        loader = Loader(DATA_DIR, verbose=False)
        _SKY["ts"] = loader.timescale()          # built-in Delta T / leap seconds
        _SKY["eph"] = loader(EPHEMERIS_FILE)
    return _SKY["ts"], _SKY["eph"]


def ensure_ephemeris() -> None:
    _sky()


def _time(dt: datetime):
    if dt.tzinfo is None:
        raise ValueError("datetime must be timezone-aware")
    if not EPHEMERIS_RANGE[0] <= dt <= EPHEMERIS_RANGE[1]:
        raise ValueError("date outside the ephemeris range 1900-2053")
    ts, _ = _sky()
    # Civil time is treated as UT1, the astrological convention (and what the Swiss
    # Ephemeris does). Since 1972 UT1 and UTC differ by under a second.
    u = dt.astimezone(timezone.utc)
    return ts.ut1(u.year, u.month, u.day, u.hour, u.minute, u.second + u.microsecond / 1e6)


def _centuries_tt(t) -> float:
    return (t.tt - 2451545.0) / 36525


def ayanamsa_mean(t, name: str) -> float:
    T = _centuries_tt(t)
    p = (5028.796195 * T + 1.1054348 * T**2 + 0.00007964 * T**3
         - 0.000023857 * T**4 - 0.0000000383 * T**5)
    return AYANAMSAS[name] + p / 3600


def _nutation_deg(t):
    dpsi, deps = iau2000a_radians(t)
    return math.degrees(float(dpsi)), math.degrees(float(deps))


def _mean_node(t) -> float:
    """Mean lunar ascending node, mean equinox of date (Meeus, ch. 47)."""
    T = _centuries_tt(t)
    return (125.0445479 - 1934.1362891 * T + 0.0020754 * T**2
            + T**3 / 467441 - T**4 / 60616000) % 360


def _placidus(t, place: Place, eps: float) -> list[float]:
    """Tropical Placidus cusps (true equinox of date), houses 1-12."""
    if abs(place.lat) >= 66:
        raise ValueError("Placidus houses are undefined beyond the polar circles")
    ramc = math.radians((float(t.gast) * 15 + place.lon) % 360)
    e, phi = math.radians(eps), math.radians(place.lat)

    def ra_to_lon(ra):
        return math.degrees(math.atan2(math.sin(ra), math.cos(ra) * math.cos(e))) % 360

    mc = ra_to_lon(ramc)
    asc = math.degrees(math.atan2(math.cos(ramc),
                                  -(math.sin(ramc) * math.cos(e) + math.tan(phi) * math.sin(e)))) % 360

    def cusp(fraction, east):
        ra = ramc + (1 if east else -1) * fraction * math.pi / 2
        for _ in range(50):
            lon = math.radians(ra_to_lon(ra))
            dec = math.asin(math.sin(e) * math.sin(lon))
            ad = math.asin(max(-1.0, min(1.0, math.tan(phi) * math.tan(dec))))
            new = ramc + (1 if east else -1) * fraction * (math.pi / 2 + ad)
            if abs(new - ra) < 1e-12:
                break
            ra = new
        return ra_to_lon(ra)

    c11, c12 = cusp(1 / 3, True), cusp(2 / 3, True)
    c9, c8 = cusp(1 / 3, False), cusp(2 / 3, False)
    cusps = [asc, (c8 + 180) % 360, (c9 + 180) % 360, (mc + 180) % 360,
             (c11 + 180) % 360, (c12 + 180) % 360, (asc + 180) % 360, c8, c9, mc, c11, c12]
    return cusps


def _sidereal_positions(dt: datetime, place: Place, ayanamsa: str):
    """Sidereal longitudes and daily speeds of the planets, plus sidereal cusps."""
    ts, eph = _sky()
    t = _time(dt)
    tt = np.array([t.tt - 0.5, t.tt, t.tt + 0.5])
    tarr = ts.tt_jd(tt)
    earth = eph["earth"]
    dpsi, deps = _nutation_deg(t)
    shift = ayanamsa_mean(t, ayanamsa) + dpsi   # true-equinox tropical -> sidereal
    out = {}
    for name, key in PLANETS:
        _, lon, _ = earth.at(tarr).observe(eph[key]).apparent().frame_latlon(ecliptic_frame)
        d = lon.degrees
        speed = ((d[2] - d[0] + 540) % 360) - 180
        out[name] = ((d[1] - shift) % 360, speed)
    node = (_mean_node(t) - ayanamsa_mean(t, ayanamsa)) % 360
    out["Rahu"] = (node, -0.0529539)
    out["Ketu"] = ((node + 180) % 360, -0.0529539)
    eps = mean_obliquity(t.tdb) / 3600 + deps
    cusps = [(c - shift) % 360 for c in _placidus(t, place, eps)]
    return out, cusps, ayanamsa_mean(t, ayanamsa)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def dms(deg: float) -> str:
    """Degrees as 12°34'56"."""
    total = round(deg * 3600)
    d, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{d:02d}°{m:02d}'{s:02d}\""


def _subdivide(start_lord: str, span: float, pos: float):
    i = DASHA_ORDER.index(start_lord)
    for k in range(9):
        lord = DASHA_ORDER[(i + k) % 9]
        part = span * DASHA_YEARS[lord] / TOTAL_YEARS
        if pos < part or k == 8:
            return lord, part, min(pos, part)
        pos -= part


def lords(lon: float) -> dict:
    """Sign, nakshatra and KP star / sub / sub-sub lords of a sidereal longitude."""
    lon %= 360
    sign = int(lon // 30)
    nak = int(lon // NAK_SPAN)
    star = DASHA_ORDER[nak % 9]
    pos_in_nak = lon - nak * NAK_SPAN
    sub, sub_span, pos_in_sub = _subdivide(star, NAK_SPAN, pos_in_nak)
    subsub, _, _ = _subdivide(sub, sub_span, pos_in_sub)
    return {
        "longitude": lon,
        "sign": SIGNS[sign],
        "deg_in_sign": lon - sign * 30,
        "sign_lord": SIGN_LORDS[sign],
        "nakshatra": NAKSHATRAS[nak],
        "pada": int(pos_in_nak // (NAK_SPAN / 4)) + 1,
        "star_lord": star,
        "sub_lord": sub,
        "sub_sub_lord": subsub,
    }


def _house_of(lon: float, cusps: list[float]) -> int:
    """KP house: a planet belongs to the house whose cusp it has passed."""
    for i in range(12):
        start, end = cusps[i], cusps[(i + 1) % 12]
        if (lon - start) % 360 < (end - start) % 360:
            return i + 1
    return 12


# ---------------------------------------------------------------------------
# Charts
# ---------------------------------------------------------------------------

def chart(dt: datetime, place: Place = MUMBAI, ayanamsa: str = "KP (Krishnamurti)") -> dict:
    """Full KP chart: planets, cusps, ayanamsa, houses and significations."""
    pos, cusps, ayan = _sidereal_positions(dt, place, ayanamsa)
    planets = []
    for name in PLANET_NAMES:
        lon, speed = pos[name]
        retro = True if name in ("Rahu", "Ketu") else speed < 0
        planets.append({"planet": name, **lords(lon), "speed": speed, "retro": retro})
    for p in planets:
        p["house"] = _house_of(p["longitude"], cusps)
    cusp_rows = [{"cusp": i + 1, **lords(c)} for i, c in enumerate(cusps)]

    owns = {n: sorted(c["cusp"] for c in cusp_rows if c["sign_lord"] == n) for n in PLANET_NAMES}
    occupies = {p["planet"]: p["house"] for p in planets}
    for p in planets:
        sl = p["star_lord"]
        p["owns"] = owns[p["planet"]]
        # KP significations: houses of the star lord (occupied, owned), then the planet's own.
        p["signifies"] = sorted({occupies[sl], *owns[sl], p["house"], *p["owns"]})

    return {"dt": dt, "place": place, "ayanamsa_name": ayanamsa, "ayanamsa": ayan,
            "planets": planets, "cusps": cusp_rows}


def house_significators(c: dict) -> list[dict]:
    """KP four-level significators for each of the 12 houses."""
    planets = c["planets"]
    out = []
    for cusp in c["cusps"]:
        h = cusp["cusp"]
        occupants = [p["planet"] for p in planets if p["house"] == h]
        owner = cusp["sign_lord"]
        out.append({
            "house": h,
            "L1 in star of occupants": [p["planet"] for p in planets if p["star_lord"] in occupants],
            "L2 occupants": occupants,
            "L3 in star of owner": [p["planet"] for p in planets if p["star_lord"] == owner],
            "L4 owner": [owner],
        })
    return out


def sunrise(dt: datetime, place: Place = MUMBAI) -> datetime | None:
    """Sunrise (upper limb, standard refraction) on the local civil date of dt."""
    ts, eph = _sky()
    local = dt.astimezone(IST)
    start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    observer = eph["earth"] + wgs84.latlon(place.lat, place.lon)
    t, ok = almanac.find_risings(observer, eph["sun"], _time(start), _time(start + timedelta(days=1)))
    for ti, good in zip(t, ok):
        if good:
            return ti.utc_datetime().astimezone(IST)
    return None


def ruling_planets(dt: datetime, place: Place = MUMBAI, ayanamsa: str = "KP (Krishnamurti)",
                   c: dict | None = None) -> dict:
    """KP ruling planets at dt. The KP day runs sunrise to sunrise."""
    c = c or chart(dt, place, ayanamsa)
    asc = c["cusps"][0]
    moon = next(p for p in c["planets"] if p["planet"] == "Moon")
    rise = sunrise(dt, place)
    day = dt.astimezone(IST)
    if rise is not None and day < rise:
        day -= timedelta(days=1)
    rp = {
        "Day lord": WEEKDAY_LORDS[day.weekday()],
        "Ascendant sign lord": asc["sign_lord"],
        "Ascendant star lord": asc["star_lord"],
        "Ascendant sub lord": asc["sub_lord"],
        "Moon sign lord": moon["sign_lord"],
        "Moon star lord": moon["star_lord"],
        "Moon sub lord": moon["sub_lord"],
    }
    return {"lords": rp, "sunrise": rise}


# ---------------------------------------------------------------------------
# Vimshottari Dasha
# ---------------------------------------------------------------------------

def _periods(lord: str, start: datetime, span_years: float, year_days: float):
    i = DASHA_ORDER.index(lord)
    out, t = [], start
    for k in range(9):
        sub = DASHA_ORDER[(i + k) % 9]
        length = span_years * DASHA_YEARS[sub] / TOTAL_YEARS
        end = t + timedelta(days=length * year_days)
        out.append({"lord": sub, "start": t, "end": end, "years": length})
        t = end
    return out


def mahadashas(birth: datetime, moon_lon: float, count: int = 12,
               year_days: float = 365.25) -> list[dict]:
    """Mahadashas from the (pre-birth) start of the dasha running at birth."""
    moon_lon %= 360
    first = lords(moon_lon)["star_lord"]
    nak = int(moon_lon // NAK_SPAN)
    elapsed = (moon_lon - nak * NAK_SPAN) / NAK_SPAN * DASHA_YEARS[first]
    t = birth - timedelta(days=elapsed * year_days)
    out, i = [], DASHA_ORDER.index(first)
    for k in range(count):
        lord = DASHA_ORDER[(i + k) % 9]
        end = t + timedelta(days=DASHA_YEARS[lord] * year_days)
        out.append({"lord": lord, "start": t, "end": end, "years": DASHA_YEARS[lord],
                    "year_days": year_days})
        t = end
    return out


def antardashas(md: dict) -> list[dict]:
    return [{**ad, "md": md["lord"]} for ad in
            _periods(md["lord"], md["start"], md["years"], md["year_days"])]


def pratyantardashas(ad: dict, year_days: float) -> list[dict]:
    return [{**pd, "md": ad["md"], "ad": ad["lord"]} for pd in
            _periods(ad["lord"], ad["start"], ad["years"], year_days)]


def all_antardashas(mds: list[dict]) -> list[dict]:
    return [ad for md in mds for ad in antardashas(md)]


def dasha_at(mds: list[dict], when: datetime) -> dict | None:
    """Running Mahadasha / Antardasha / Pratyantardasha at `when`."""
    for md in mds:
        if md["start"] <= when < md["end"]:
            for ad in antardashas(md):
                if ad["start"] <= when < ad["end"]:
                    for pd in pratyantardashas(ad, md["year_days"]):
                        if pd["start"] <= when < pd["end"]:
                            return {"md": md, "ad": ad, "pd": pd}
    return None


def find_antardasha(mds: list[dict], md_lord: str, ad_lord: str) -> dict | None:
    for ad in all_antardashas(mds):
        if ad["md"] == md_lord and ad["lord"] == ad_lord:
            return ad
    return None
