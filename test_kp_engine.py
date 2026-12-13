"""Cross-check the Skyfield KP engine against the Swiss Ephemeris.

Run:  python tests/test_kp_engine.py      (or: pytest tests)
Needs `pip install pyswisseph` for the cross-check; it is a test-only dependency.
"""
import os
import random
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kp_engine as kp  # noqa: E402

try:
    import swisseph as swe
except ImportError:  # pragma: no cover
    swe = None

SWE_PLANETS = {"Sun": 0, "Moon": 1, "Mercury": 2, "Venus": 3, "Mars": 4, "Jupiter": 5, "Saturn": 6}
SWE_AYAN = {"KP (Krishnamurti)": 5, "Lahiri (Chitrapaksha)": 1}
CITIES = [kp.MUMBAI, kp.Place("Delhi", 28.6139, 77.2090), kp.Place("Chennai", 13.0827, 80.2707),
          kp.Place("Kolkata", 22.5726, 88.3639), kp.Place("London", 51.5074, -0.1278)]


def _arcsec(a, b):
    return abs(((a - b + 180) % 360) - 180) * 3600


def _swe_chart(dt, place, ayan):
    swe.set_sid_mode(SWE_AYAN[ayan])
    u = dt.astimezone(timezone.utc)
    jd = swe.julday(u.year, u.month, u.day, u.hour + u.minute / 60 + u.second / 3600)
    flags = swe.FLG_SWIEPH | swe.FLG_SIDEREAL | swe.FLG_SPEED
    pl = {n: swe.calc_ut(jd, i, flags)[0] for n, i in SWE_PLANETS.items()}
    pl["Rahu"] = swe.calc_ut(jd, swe.MEAN_NODE, flags)[0]
    cusps = swe.houses_ex(jd, place.lat, place.lon, b"P", swe.FLG_SIDEREAL)[0][:12]
    return pl, cusps


def test_against_swiss_ephemeris(samples=300, seed=7):
    if swe is None:
        print("SKIP: pyswisseph not installed")
        return
    rng = random.Random(seed)
    start = datetime(1950, 1, 1, tzinfo=timezone.utc)
    worst_pl, worst_cusp, lord_mismatch, total = 0.0, 0.0, 0, 0
    for _ in range(samples):
        dt = start + timedelta(days=rng.uniform(0, 365.25 * 100))
        place, ayan = rng.choice(CITIES), rng.choice(list(SWE_AYAN))
        c = kp.chart(dt, place, ayan)
        pl, cusps = _swe_chart(dt, place, ayan)
        for p in c["planets"]:
            ref = pl["Rahu"][0] + (180 if p["planet"] == "Ketu" else 0) if p["planet"] in ("Rahu", "Ketu") \
                else pl[p["planet"]][0]
            worst_pl = max(worst_pl, _arcsec(p["longitude"], ref))
            total += 1
            if kp.lords(ref)["sub_lord"] != p["sub_lord"]:
                lord_mismatch += 1
            if p["planet"] not in ("Rahu", "Ketu") and abs(pl[p["planet"]][3]) > 0.01:
                assert (pl[p["planet"]][3] < 0) == p["retro"], (dt, p["planet"])
        for i, cu in enumerate(c["cusps"]):
            worst_cusp = max(worst_cusp, _arcsec(cu["longitude"], cusps[i]))
    print(f"worst planet diff {worst_pl:.2f}\"  worst cusp diff {worst_cusp:.2f}\"  "
          f"sub-lord mismatches {lord_mismatch}/{total}")
    assert worst_pl < 5, worst_pl          # planets within 5 arcsec
    assert worst_cusp < 30, worst_cusp     # cusps within 30 arcsec (sidereal-time model differences)
    assert lord_mismatch <= total * 0.002


def test_sub_lord_table():
    # 0°00' Aries is Ketu star, Ketu sub; Ketu sub spans 0°46'40".
    assert kp.lords(0.0)["sub_lord"] == "Ketu"
    assert kp.lords(0.78)["sub_lord"] == "Venus"
    assert kp.lords(13.34)["star_lord"] == "Venus" and kp.lords(13.34)["sub_lord"] == "Venus"
    # Last sub of Revati (Mercury star) is Saturn.
    assert kp.lords(359.99)["star_lord"] == "Mercury" and kp.lords(359.99)["sub_lord"] == "Saturn"


def test_dasha_sequence_is_contiguous():
    c = kp.chart(kp.BANK_NIFTY_CHART)
    moon = next(p for p in c["planets"] if p["planet"] == "Moon")["longitude"]
    mds = kp.mahadashas(kp.BANK_NIFTY_CHART, moon)
    assert mds[0]["lord"] == "Venus"
    for a, b in zip(mds, mds[1:]):
        assert a["end"] == b["start"]
    ads = kp.antardashas(mds[0])
    assert abs((ads[-1]["end"] - mds[0]["end"]).total_seconds()) < 1
    assert kp.dasha_at(mds, kp.BANK_NIFTY_CHART)["md"]["lord"] == "Venus"


if __name__ == "__main__":
    test_sub_lord_table()
    test_dasha_sequence_is_contiguous()
    test_against_swiss_ephemeris()
    print("all tests passed")
