import math
import os
import sqlite3
import time
from datetime import date, datetime, time as dtime, timedelta
from urllib.parse import quote as urlquote
from zoneinfo import ZoneInfo

import altair as alt
import pandas as pd
import requests
import streamlit as st
from streamlit_autorefresh import st_autorefresh

# Load settings from a local .env file if present (never upload .env).
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# TLS: verify certificates with the operating system's trust store when the optional
# `truststore` package is installed. This makes HTTPS work behind company proxies and
# antivirus tools that install their own root certificate, on Windows, macOS and Linux.
try:
    import truststore
    truststore.inject_into_ssl()
except ImportError:
    pass
# A CA-bundle variable that points at a missing file breaks every request; ignore it.
for _var in ("REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"):
    if os.getenv(_var) and not os.path.exists(os.environ[_var]):
        os.environ.pop(_var)

try:
    import kp_engine as kp
    KP_IMPORT_ERROR = None
except Exception as e:  # missing package
    kp = None
    KP_IMPORT_ERROR = f"{type(e).__name__}: {e}. Run: pip install -r requirements.txt"

TZ = ZoneInfo("Asia/Kolkata")
DB = os.getenv("ABNTM_DB", "abntm_live.db")
st.set_page_config(page_title="ABNTM | Astro Bank Nifty", page_icon="📈", layout="wide")
st.markdown("""
<style>
.stApp{background:#f4f6fb;color:#15233b}.block-container{padding-top:1rem;max-width:1500px}
.hero{background:linear-gradient(115deg,#101f3c,#243d66);padding:24px 28px;border-radius:18px;color:white;margin-bottom:18px}
.hero h1{font-size:30px;margin:0 0 6px;color:white}.hero p{color:#d7e2f5;margin:0}
.metric{background:white;border:1px solid #e3e8f1;border-radius:14px;padding:16px;min-height:105px;margin-bottom:10px}
.metric-label{font-size:12px;color:#65738b;text-transform:uppercase;letter-spacing:.06em}
.metric-value{font-size:24px;font-weight:700;color:#14233d;margin-top:7px}
.metric-sub{font-size:12px;color:#68778e;margin-top:4px}
.panel{background:white;border:1px solid #e3e8f1;border-radius:14px;padding:18px;margin-bottom:12px}
.panel h4{margin:.2rem 0 .6rem}.panel table{width:100%;font-size:14px}.panel td{padding:2px 0}
.panel td:last-child{text-align:right;font-weight:600}
.up{color:#0a7d3b}.down{color:#b42318}.flat{color:#65738b}
</style>""", unsafe_allow_html=True)


def db():
    c = sqlite3.connect(DB, check_same_thread=False)
    c.execute("""CREATE TABLE IF NOT EXISTS quote_snapshots(
    ts_ist TEXT,instrument TEXT,last_price REAL,open REAL,high REAL,low REAL,
    prev_close REAL,source TEXT,PRIMARY KEY(ts_ist,instrument))""")
    c.commit()
    return c


def to_float(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def fmt(x, d=2):
    return f"{x:,.{d}f}" if x is not None and not (isinstance(x, float) and math.isnan(x)) else "—"


def pct(x):
    return f"{x:+.2f}%" if x is not None else "—"


def tone(x):
    return "up" if x and x > 0 else "down" if x and x < 0 else "flat"


# ---------------------------------------------------------------------------
# Yahoo Finance (free, no account). Used for quotes, candles, history, breadth, VIX.
# ---------------------------------------------------------------------------

HTTP = requests.Session()
HTTP.headers["User-Agent"] = "Mozilla/5.0 (ABNTM dashboard)"
YAHOO = "https://query1.finance.yahoo.com"
BANKNIFTY = "^NSEBANK"
DEFAULT_BREADTH = ("HDFCBANK.NS,ICICIBANK.NS,SBIN.NS,KOTAKBANK.NS,AXISBANK.NS,INDUSINDBK.NS,"
                   "BANKBARODA.NS,PNB.NS,FEDERALBNK.NS,IDFCFIRSTB.NS,AUBANK.NS,CANBK.NS")
BREADTH_SYMBOLS = [s.strip() for s in os.getenv("ABNTM_BREADTH_SYMBOLS", DEFAULT_BREADTH).split(",") if s.strip()]


def _yahoo_chart(symbol, interval, range_=None, period1=None):
    params = {"interval": interval}
    if period1 is not None:
        params.update(period1=period1, period2=int(time.time()))
    else:
        params["range"] = range_
    r = HTTP.get(f"{YAHOO}/v8/finance/chart/{urlquote(symbol)}", params=params, timeout=15)
    r.raise_for_status()
    res = (r.json().get("chart") or {}).get("result") or []
    if not res:
        raise ValueError(f"Yahoo Finance returned no data for {symbol}")
    return res[0]


def _frame(res):
    if not res.get("timestamp"):
        return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
    q = res["indicators"]["quote"][0]
    df = pd.DataFrame({k: q.get(k) for k in ["open", "high", "low", "close", "volume"]},
                      index=pd.to_datetime(res["timestamp"], unit="s", utc=True).tz_convert(TZ))
    return df.dropna(subset=["close"])


@st.cache_data(ttl=4, show_spinner=False)
def yahoo_intraday(symbol=BANKNIFTY):
    res = _yahoo_chart(symbol, "1m", "1d")
    return res["meta"], _frame(res)


@st.cache_data(ttl=300, show_spinner=False)
def yahoo_daily(symbol=BANKNIFTY, range_="6mo"):
    return _frame(_yahoo_chart(symbol, "1d", range_))


@st.cache_data(ttl=6 * 3600, show_spinner=False)
def yahoo_history(symbol=BANKNIFTY):
    return _frame(_yahoo_chart(symbol, "1d", period1=0))


@st.cache_data(ttl=30, show_spinner=False)
def yahoo_breadth(symbols):
    r = HTTP.get(f"{YAHOO}/v7/finance/spark",
                 params={"symbols": ",".join(symbols), "range": "1d", "interval": "5m"}, timeout=15)
    r.raise_for_status()
    rows = []
    for item in (r.json().get("spark") or {}).get("result") or []:
        meta = (item.get("response") or [{}])[0].get("meta", {})
        ltp, prev = to_float(meta.get("regularMarketPrice")), to_float(meta.get("chartPreviousClose"))
        rows.append({"symbol": item.get("symbol"), "name": meta.get("shortName") or meta.get("longName"),
                     "ltp": ltp, "prev": prev,
                     "change": (ltp / prev - 1) * 100 if ltp and prev else None})
    return pd.DataFrame(rows)


@st.cache_data(ttl=30, show_spinner=False)
def india_vix():
    meta = _yahoo_chart("^INDIAVIX", "5m", "1d")["meta"]
    return to_float(meta.get("regularMarketPrice")), to_float(meta.get("chartPreviousClose"))


# ---------------------------------------------------------------------------
# Quote providers. Each returns (quote, error):
#   quote = {"ltp","open","high","low","prev_close","ts"} or None
# All providers are read-only market data. No orders are ever placed.
# ---------------------------------------------------------------------------

def yahoo_quote():
    try:
        meta, candles = yahoo_intraday()
        has = not candles.empty
        quote = {
            "ltp": to_float(meta.get("regularMarketPrice")),
            "open": float(candles["open"].iloc[0]) if has else None,
            "high": to_float(meta.get("regularMarketDayHigh")) or (float(candles["high"].max()) if has else None),
            "low": to_float(meta.get("regularMarketDayLow")) or (float(candles["low"].min()) if has else None),
            "prev_close": to_float(meta.get("chartPreviousClose") or meta.get("previousClose")),
            "ts": datetime.fromtimestamp(meta["regularMarketTime"], TZ) if meta.get("regularMarketTime") else None,
        }
        if quote["ltp"] is None:
            return None, "Yahoo Finance response had no last price."
        return quote, None
    except Exception as e:
        return None, f"Yahoo Finance request failed: {e}"


@st.cache_data(ttl=4, show_spinner=False)
def fyers_quote():
    app_id = os.getenv("FYERS_APP_ID"); token = os.getenv("FYERS_ACCESS_TOKEN")
    symbol = os.getenv("FYERS_BANKNIFTY_SYMBOL", "NSE:NIFTYBANK-INDEX")
    try:
        r = HTTP.get("https://api-t1.fyers.in/data/quotes", params={"symbols": symbol},
                     headers={"Authorization": f"{app_id}:{token}"}, timeout=10)
        try:
            data = r.json()
        except ValueError:
            r.raise_for_status(); raise
        if data.get("s") != "ok" or not data.get("d"):
            return None, "Fyers API response: " + str(data.get("message") or data)
        v = data["d"][0].get("v", {})
        if not isinstance(v, dict) or v.get("s") == "error":
            return None, "Fyers returned no quote. Check FYERS_BANKNIFTY_SYMBOL."
        tt = to_float(v.get("tt"))
        return {
            "ltp": to_float(v.get("lp")), "open": to_float(v.get("open_price")),
            "high": to_float(v.get("high_price")), "low": to_float(v.get("low_price")),
            "prev_close": to_float(v.get("prev_close_price")),
            "ts": datetime.fromtimestamp(tt, TZ) if tt else None,
        }, None
    except Exception as e:
        return None, f"Fyers quote request failed: {e}"


@st.cache_data(ttl=30, show_spinner=False)
def fyers_option_chain():
    """Bank Nifty option-chain OI and PCR from Fyers (needs a free Fyers account)."""
    app_id = os.getenv("FYERS_APP_ID"); token = os.getenv("FYERS_ACCESS_TOKEN")
    symbol = os.getenv("FYERS_BANKNIFTY_SYMBOL", "NSE:NIFTYBANK-INDEX")
    try:
        r = HTTP.get("https://api-t1.fyers.in/data/options-chain-v3",
                     params={"symbol": symbol, "strikecount": 10},
                     headers={"Authorization": f"{app_id}:{token}"}, timeout=10)
        data = r.json()
        if data.get("s") != "ok":
            return None, "Fyers option chain: " + str(data.get("message") or data)
        d = data.get("data") or {}
        chain = [x for x in d.get("optionsChain") or [] if x.get("option_type") in ("CE", "PE")]
        call_oi = to_float(d.get("callOi")) or sum(to_float(x.get("oi")) or 0 for x in chain if x["option_type"] == "CE")
        put_oi = to_float(d.get("putOi")) or sum(to_float(x.get("oi")) or 0 for x in chain if x["option_type"] == "PE")
        by_strike = {}
        for x in chain:
            by_strike.setdefault(to_float(x.get("strike_price")), {})[x["option_type"]] = to_float(x.get("oi")) or 0
        max_ce = max(by_strike.items(), key=lambda kv: kv[1].get("CE", 0), default=(None, {}))[0]
        max_pe = max(by_strike.items(), key=lambda kv: kv[1].get("PE", 0), default=(None, {}))[0]
        return {"call_oi": call_oi, "put_oi": put_oi, "pcr": put_oi / call_oi if call_oi else None,
                "max_call_oi_strike": max_ce, "max_put_oi_strike": max_pe}, None
    except Exception as e:
        return None, f"Fyers option chain request failed: {e}"


@st.cache_data(ttl=4, show_spinner=False)
def motilal_quote():
    headers = {
        "Accept": "application/json", "Content-Type": "application/json",
        "User-Agent": "ABNTM/1.3.0",
        "Authorization": os.getenv("MOTILAL_AUTH_TOKEN"),
        "ApiKey": os.getenv("MOTILAL_API_KEY"),
        "ClientLocalIp": os.getenv("MOTILAL_CLIENT_LOCAL_IP"),
        "ClientPublicIp": os.getenv("MOTILAL_CLIENT_PUBLIC_IP"),
        "MacAddress": os.getenv("MOTILAL_MAC_ADDRESS"),
        "SourceId": "WEB", "osname": os.getenv("MOTILAL_OS_NAME", "Windows"),
        "osversion": os.getenv("MOTILAL_OS_VERSION", "10"),
        "browsername": os.getenv("MOTILAL_BROWSER_NAME", "Chrome"),
        "browserversion": os.getenv("MOTILAL_BROWSER_VERSION", ""),
        "apisecretkey": os.getenv("MOTILAL_API_SECRET"),
        "accesstoken": os.getenv("MOTILAL_ACCESS_TOKEN"),
        "productname": "ABNTM", "productversion": "1.3"
    }
    payload = {"exchangename": "NSE", "scripcode": os.getenv("MOTILAL_BANKNIFTY_INDEX_CODE")}
    try:
        response = HTTP.post("https://openapi.motilaloswal.com/rest/report/v3/getindexltpdata",
                             json=payload, headers=headers, timeout=10)
        response.raise_for_status()
        data = response.json()
        if data.get("status") != "SUCCESS":
            return None, "Motilal API response: " + str(data.get("message", "Unknown error"))
        rows = data.get("data", [])
        if isinstance(rows, dict): rows = [rows]
        if not rows: return None, "Motilal returned no index quote. Check Bank Nifty index code."
        q = rows[0]
        return {"ltp": to_float(q.get("ltp")), "open": to_float(q.get("open")), "high": to_float(q.get("high")),
                "low": to_float(q.get("low")), "prev_close": to_float(q.get("close")), "ts": None}, None
    except Exception as e:
        return None, f"Motilal quote request failed: {e}"


PROVIDERS = {
    "Yahoo Finance (free, no account)": {
        "fetch": yahoo_quote, "required": [],
        "note": "No account, keys or static IP needed. Unofficial source; prices may be delayed. Good for research and testing.",
        "link": "https://finance.yahoo.com/quote/%5ENSEBANK/"},
    "Fyers API (free, data needs no static IP)": {
        "fetch": fyers_quote, "required": ["FYERS_APP_ID", "FYERS_ACCESS_TOKEN"],
        "note": "Free with a Fyers account. Fyers states static IP is needed only for order placement, not data APIs. Access token must be regenerated daily via Fyers login.",
        "link": "https://myapi.fyers.in/docsv3"},
    "Motilal Oswal API": {
        "fetch": motilal_quote,
        "required": ["MOTILAL_API_KEY", "MOTILAL_AUTH_TOKEN", "MOTILAL_ACCESS_TOKEN", "MOTILAL_API_SECRET",
                     "MOTILAL_CLIENT_LOCAL_IP", "MOTILAL_CLIENT_PUBLIC_IP", "MOTILAL_MAC_ADDRESS",
                     "MOTILAL_BANKNIFTY_INDEX_CODE"],
        "note": "Requires Motilal API registration, IP and MAC headers.",
        "link": "https://invest.motilaloswal.com/moAPI"},
    "Research / offline": None,
}
FYERS_READY = all(os.getenv(v) for v in ["FYERS_APP_ID", "FYERS_ACCESS_TOKEN"])


# ---------------------------------------------------------------------------
# Technical analysis
# ---------------------------------------------------------------------------

def ema(s, n):
    return s.ewm(span=n, adjust=False).mean()


def rsi(s, n=14):
    d = s.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / dn)


def market_structure(candles, daily):
    """Opening range, CPR, EMA20/50, RSI14 and ATR14 for the latest session."""
    if candles.empty:
        return None
    session_day = candles.index[-1].date()
    s = candles[candles.index.date == session_day]
    close = s["close"]
    out = {"session_day": session_day, "ltp": float(close.iloc[-1]), "candles": s,
           "ema20": float(ema(close, 20).iloc[-1]) if len(close) >= 20 else None,
           "ema50": float(ema(close, 50).iloc[-1]) if len(close) >= 50 else None,
           "rsi": float(rsi(close).iloc[-1]) if len(close) > 14 else None}
    first15 = s[s.index.time < dtime(9, 30)]
    out["or_high"] = float(first15["high"].max()) if not first15.empty else None
    out["or_low"] = float(first15["low"].min()) if not first15.empty else None
    vol = s["volume"].fillna(0)
    out["vwap"] = float(((s["high"] + s["low"] + s["close"]) / 3 * vol).sum() / vol.sum()) if vol.sum() > 0 else None
    prev = daily[daily.index.date < session_day] if daily is not None and not daily.empty else None
    if prev is not None and not prev.empty:
        h, l, c = (float(prev[k].iloc[-1]) for k in ("high", "low", "close"))
        p = (h + l + c) / 3; bc = (h + l) / 2; tc = 2 * p - bc
        out["cpr"] = {"pivot": p, "tc": max(tc, bc), "bc": min(tc, bc), "r1": 2 * p - l, "s1": 2 * p - h,
                      "prev_day": prev.index[-1].date()}
        tr = pd.concat([prev["high"] - prev["low"], (prev["high"] - prev["close"].shift()).abs(),
                        (prev["low"] - prev["close"].shift()).abs()], axis=1).max(axis=1)
        out["atr14"] = float(tr.tail(14).mean())
    else:
        out["cpr"] = None; out["atr14"] = None
    return out


# ---------------------------------------------------------------------------
# Astrology (KP engine)
# ---------------------------------------------------------------------------

PLACES = {
    "Mumbai (NSE)": (18.9750, 72.8258), "New Delhi": (28.6139, 77.2090),
    "Chennai": (13.0827, 80.2707), "Kolkata": (22.5726, 88.3639), "Bengaluru": (12.9716, 77.5946),
}


@st.cache_resource(show_spinner="Loading the KP engine (first run downloads 17 MB of NASA JPL planet data)…")
def engine_status():
    if kp is None:
        return False, KP_IMPORT_ERROR
    try:
        kp.ensure_ephemeris()
        return True, None
    except Exception as e:
        return False, f"Could not load the JPL ephemeris: {e}"


@st.cache_data(ttl=24 * 3600, show_spinner=False, max_entries=500)
def kp_chart(iso, place, ayan):
    return kp.chart(datetime.fromisoformat(iso), place, ayan)


@st.cache_data(ttl=24 * 3600, show_spinner=False, max_entries=2000)
def kp_ruling(iso, place, ayan):
    dt = datetime.fromisoformat(iso)
    return kp.ruling_planets(dt, place, ayan, c=kp_chart(iso, place, ayan))


def astro_score(rp_lords, natal_sig, bull, bear):
    """Experimental KP rule: each distinct ruling planet scores +1 if, in the Bank Nifty
    chart, it signifies a 'bullish' house and no 'bearish' house; -1 for the reverse."""
    rows, score = [], 0
    for p in dict.fromkeys(rp_lords.values()):
        s = set(natal_sig.get(p, ()))
        b, r = bool(s & bull), bool(s & bear)
        v = int(b) - int(r)
        score += v
        rows.append({"Ruling planet": p, "Signifies (Bank Nifty chart)": ", ".join(map(str, sorted(s))),
                     "Bullish houses hit": ", ".join(map(str, sorted(s & bull))) or "—",
                     "Bearish houses hit": ", ".join(map(str, sorted(s & bear))) or "—", "Points": v})
    return score, rows


@st.cache_data(ttl=6 * 3600, show_spinner=False)
def astro_backtest(sessions, place, ayan, natal_sig_items, bull, bear):
    hist = yahoo_history()
    ret = hist["close"].pct_change() * 100
    natal = dict(natal_sig_items)
    rows = []
    for ts_, r in ret.dropna().tail(sessions).items():
        dt = datetime.combine(ts_.date(), dtime(9, 15), TZ)
        rp = kp_ruling(dt.isoformat(), place, ayan)["lords"]  # cached per session: survives auto-refresh reruns
        sc, _ = astro_score(rp, natal, set(bull), set(bear))
        rows.append({"date": ts_.date(), "score": sc, "return_pct": r})
    return pd.DataFrame(rows)


def dasha_research(hist, periods, now):
    rows = []
    for p in periods:
        seg = hist[(hist.index >= p["start"]) & (hist.index < p["end"])]
        if len(seg) < 2:
            continue
        before = hist[hist.index < p["start"]]
        base = float(before["close"].iloc[-1]) if not before.empty else float(seg["open"].iloc[0])
        close = seg["close"]
        rows.append({
            "Period": f"{p.get('md', p['lord'])}–{p['lord']}" if "md" in p else p["lord"],
            "Start": p["start"].date(), "End": p["end"].date(),
            "Partial": "yes" if before.empty or p["end"] > now else "",
            "Sessions": len(seg),
            "Return %": (float(close.iloc[-1]) / base - 1) * 100,
            "High": float(seg["high"].max()), "Low": float(seg["low"].min()),
            "Max drawdown %": float((close / close.cummax() - 1).min() * 100),
            "Volatility % (ann.)": float(close.pct_change().std() * math.sqrt(252) * 100),
            "Up days %": float((close.pct_change().dropna() > 0).mean() * 100),
        })
    return pd.DataFrame(rows)


def planet_table(planets):
    return pd.DataFrame([{
        "Planet": p["planet"] + (" (R)" if p["retro"] and p["planet"] not in ("Rahu", "Ketu") else ""),
        "Sign": p["sign"], "Degree": kp.dms(p["deg_in_sign"]),
        "Nakshatra": f"{p['nakshatra']} {p['pada']}", "Sign lord": p["sign_lord"],
        "Star lord": p["star_lord"], "Sub lord": p["sub_lord"], "Sub-sub lord": p["sub_sub_lord"],
        "House": p["house"], "Signifies": ", ".join(map(str, p["signifies"])),
    } for p in planets])


def cusp_table(cusps):
    return pd.DataFrame([{
        "Cusp": c["cusp"], "Sign": c["sign"], "Degree": kp.dms(c["deg_in_sign"]),
        "Nakshatra": f"{c['nakshatra']} {c['pada']}", "Sign lord": c["sign_lord"],
        "Star lord": c["star_lord"], "Sub lord": c["sub_lord"], "Sub-sub lord": c["sub_sub_lord"],
    } for c in cusps])


def price_chart(df, height=300):
    """Line chart scaled to the data (not from zero), times shown as IST wall clock."""
    d = df.copy()
    d.index = d.index.tz_localize(None).tz_localize("UTC")  # IST wall-clock, rendered with a UTC scale
    d = d.reset_index(names="time").melt("time", var_name="Series", value_name="Price").dropna()
    d["IST"] = d["time"].dt.strftime("%H:%M")
    colors = {"Close": "#243d66", "EMA20": "#e07b39", "EMA50": "#2a9d8f"}
    series = [s for s in colors if s in d["Series"].unique()]
    ch = alt.Chart(d).mark_line(strokeWidth=1.6).encode(
        x=alt.X("time:T", title=None, scale=alt.Scale(type="utc"), axis=alt.Axis(format="%H:%M", labelAngle=0)),
        y=alt.Y("Price:Q", title=None, scale=alt.Scale(zero=False)),
        color=alt.Color("Series:N", scale=alt.Scale(domain=series, range=[colors[s] for s in series]),
                        legend=alt.Legend(orient="top", title=None)),
        tooltip=[alt.Tooltip("IST:N"), alt.Tooltip("Series:N"), alt.Tooltip("Price:Q", format=",.2f")],
    ).properties(height=height)
    st.altair_chart(ch, width="stretch")


def metric(label, value, sub=""):
    st.markdown(f'<div class="metric"><div class="metric-label">{label}</div><div class="metric-value">{value}</div>'
                f'<div class="metric-sub">{sub}</div></div>', unsafe_allow_html=True)


def panel(title, subtitle, rows, footer=""):
    body = "".join(f"<tr><td>{k}</td><td>{v}</td></tr>" for k, v in rows)
    st.markdown(f'<div class="panel"><b>{title}</b><p class="metric-sub">{subtitle}</p>'
                f'<table>{body}</table><p class="metric-sub">{footer}</p></div>', unsafe_allow_html=True)


# ---------------------------------------------------------------------------
# Page
# ---------------------------------------------------------------------------

now = datetime.now(TZ)
st.markdown('<div class="hero"><h1>ABNTM 1.3</h1><p>Astro Bank Nifty Trading Model · Research-led market dashboard</p></div>',
            unsafe_allow_html=True)

with st.sidebar:
    st.markdown("### Control centre")
    source = st.selectbox("Data source", list(PROVIDERS.keys()), index=0)
    refresh = st.selectbox("Refresh interval", ["5 seconds", "10 seconds", "30 seconds", "60 seconds"], index=1)
    refresh_seconds = int(refresh.split()[0])
    st.caption("Read-only market data in this build. No orders are placed.")
    provider = PROVIDERS[source]
    if provider:
        st.caption(provider["note"])
        if provider["required"]:
            with st.expander("Settings status", expanded=False):
                for var in provider["required"]:
                    st.markdown(f"{'✅' if os.getenv(var) else '❌'} `{var}`")
                st.caption("Values are never shown. Set them in a local .env file.")
    st.divider()
    st.markdown("### Astrology settings")
    live = st.toggle("Use current date & time", value=True,
                     help="On: charts follow today's date and time and update with each refresh.")
    if live:
        moment = now.replace(second=0, microsecond=0)
    else:
        d = st.date_input("Chart date", value=now.date(), min_value=date(1900, 1, 2), max_value=date(2053, 9, 30))
        t = st.time_input("Chart time (IST)", value=dtime(9, 15), step=300)
        moment = datetime.combine(d, t, TZ)
    place_name = st.selectbox("Place", list(PLACES) + ["Custom"], index=0)
    if place_name == "Custom":
        lat = st.number_input("Latitude (° north)", -65.0, 65.0, 18.975, format="%.4f")
        lon = st.number_input("Longitude (° east)", -180.0, 180.0, 72.8258, format="%.4f")
    else:
        lat, lon = PLACES[place_name]
    ayan = st.selectbox("Ayanamsa", list(kp.AYANAMSAS) if kp else ["KP (Krishnamurti)"], index=0)
    year_label = st.selectbox("Dasha year length", list(kp.YEAR_LENGTHS) if kp else ["365.25 days (Julian)"], index=0)
    with st.expander("Bank Nifty reference chart"):
        ref_d = st.date_input("Reference date", value=date(2003, 9, 15), min_value=date(1900, 1, 2),
                              max_value=date(2053, 9, 30))
        ref_t = st.time_input("Reference time (IST)", value=dtime(9, 55), step=60)
        st.caption("Default: 15 Sep 2003, 09:55 IST, Mumbai.")
    st.divider()
    st.markdown("### Model status")
    ENGINE_OK, ENGINE_ERR = engine_status()
    status_slot = st.empty()

place = kp.Place(place_name, lat, lon) if kp else None
ref_place = kp.Place("Mumbai", *PLACES["Mumbai (NSE)"]) if kp else None
ref_dt = datetime.combine(ref_d, ref_t, TZ)

transit = natal = rp = None
astro_error = ENGINE_ERR
if ENGINE_OK:
    try:
        transit = kp_chart(moment.isoformat(), place, ayan)
        rp = kp_ruling(moment.isoformat(), place, ayan)
        natal = kp_chart(ref_dt.isoformat(), ref_place, ayan)
    except Exception as e:
        astro_error = f"{type(e).__name__}: {e}"
with status_slot.container():
    if transit is not None:
        st.success(f"Astrology/KP engine: active · {kp.VERSION} · {ayan} ayanamsa {kp.dms(transit['ayanamsa'])}")
    else:
        st.error(f"Astrology/KP engine unavailable — {astro_error}")

if provider:
    st_autorefresh(interval=refresh_seconds * 1000, key="abntm_refresh")
st.caption(f"India time: {now.strftime('%a %d %b %Y, %I:%M:%S %p')} IST")

quote = None
if provider:
    missing = [x for x in provider["required"] if not os.getenv(x)]
    if missing:
        st.warning(f"{source} setup incomplete. Configure: " + ", ".join(missing))
        st.markdown("Your API keys and tokens stay on your own computer/server. Never paste passwords, API secrets, TOTP seeds or access tokens into chat tools.")
        st.markdown(f"[{source} documentation]({provider['link']})")
    else:
        quote, error = provider["fetch"]()
        if error:
            st.warning(error)
        else:
            ltp = quote["ltp"]; prev = quote["prev_close"]
            change = (ltp / prev - 1) * 100 if ltp and prev else None
            cols = st.columns(4)
            with cols[0]: metric("Bank Nifty LTP", fmt(ltp), f"{change:+.2f}% vs previous close" if change is not None else "")
            with cols[1]: metric("Session high", fmt(quote["high"]))
            with cols[2]: metric("Session low", fmt(quote["low"]))
            with cols[3]: metric("Session open", fmt(quote["open"]))
            stamp = quote["ts"].strftime('%d %b %Y, %I:%M:%S %p IST') if quote["ts"] else "not provided by source (request time used)"
            st.caption(f"Source: {source} · Quote time: {stamp}")
            if quote["ts"] and (now - quote["ts"]) > timedelta(minutes=30):
                st.info(f"Market closed — showing the last session ({quote['ts'].strftime('%a %d %b')}). "
                        "NSE trades Mon–Fri, 09:15–15:30 IST.")
            con = db()
            con.execute("INSERT OR REPLACE INTO quote_snapshots VALUES(?,?,?,?,?,?,?,?)",
                        (now.isoformat(timespec="seconds"), "NIFTY BANK", ltp, quote["open"], quote["high"],
                         quote["low"], prev, source))
            con.commit(); con.close()
else:
    st.info("Offline mode selected. No market value is shown as live.")

# Technicals and breadth always come from Yahoo (free); the quote source above may differ.
ms = ms_error = breadth = breadth_error = vix = vix_error = None
if provider:
    try:
        _, candles = yahoo_intraday()
        ms = market_structure(candles, yahoo_daily())
    except Exception as e:
        ms_error = f"Candles unavailable: {e}"
    try:
        breadth = yahoo_breadth(tuple(BREADTH_SYMBOLS))
    except Exception as e:
        breadth_error = f"Breadth unavailable: {e}"
    try:
        vix = india_vix()
    except Exception as e:
        vix_error = f"India VIX unavailable: {e}"
ltp_now = (quote or {}).get("ltp") or (ms or {}).get("ltp")

tabs = st.tabs(["Daily cockpit", "Astro & KP", "Signals & risk", "Dasha research", "Data & sources"])

# ---- Daily cockpit -------------------------------------------------------
with tabs[0]:
    st.markdown("### Today's trading cockpit")
    if ms:
        chart_df = pd.DataFrame({"Close": ms["candles"]["close"],
                                 "EMA20": ema(ms["candles"]["close"], 20), "EMA50": ema(ms["candles"]["close"], 50)})
        st.markdown(f"**Bank Nifty intraday, 1-minute — {ms['session_day'].strftime('%a %d %b %Y')}**")
        price_chart(chart_df)
    elif provider is None:
        con = db()
        hist_snap = pd.read_sql_query("SELECT ts_ist,last_price FROM quote_snapshots WHERE instrument='NIFTY BANK' ORDER BY ts_ist DESC LIMIT 500", con)
        con.close()
        if len(hist_snap) > 1:
            st.markdown("**Saved quote snapshots**")
            hist_snap["ts_ist"] = pd.to_datetime(hist_snap["ts_ist"])
            st.line_chart(hist_snap.sort_values("ts_ist").set_index("ts_ist")["last_price"], height=280)
    c1, c2, c3 = st.columns(3)
    with c1:
        if ms:
            cpr = ms["cpr"] or {}
            def rel(level):
                if level is None or ltp_now is None: return ""
                return ' <span class="up">▲ above</span>' if ltp_now > level else ' <span class="down">▼ below</span>'
            panel("Market structure", "Opening range · CPR · EMA20/50 · RSI14 · VWAP", [
                ("Opening range (09:15–09:30)", f"{fmt(ms['or_low'])} – {fmt(ms['or_high'])}"),
                ("CPR (TC / P / BC)", f"{fmt(cpr.get('tc'))} / {fmt(cpr.get('pivot'))} / {fmt(cpr.get('bc'))}"),
                ("R1 / S1", f"{fmt(cpr.get('r1'))} / {fmt(cpr.get('s1'))}"),
                ("EMA20", fmt(ms["ema20"]) + rel(ms["ema20"])),
                ("EMA50", fmt(ms["ema50"]) + rel(ms["ema50"])),
                ("RSI14 (1-min)", fmt(ms["rsi"], 1)),
                ("VWAP", fmt(ms["vwap"]) if ms["vwap"] else "n/a"),
            ], "CPR from the previous session" + (f" ({cpr['prev_day'].strftime('%d %b')})" if cpr else "") +
               ". VWAP needs traded volume; the free index feed has none.")
        else:
            panel("Market structure", "Opening range · CPR · EMA20/50 · RSI14", [],
                  ms_error or "Choose a live data source to load candles.")
    with c2:
        rows = []
        if vix:
            v, vp = vix
            rows += [("India VIX", f"{fmt(v)} <span class='{tone(v - vp if v and vp else 0)}'>{pct((v / vp - 1) * 100 if v and vp else None)}</span>")]
            if ltp_now and v:
                rows += [("Implied 1-day move (±)", fmt(ltp_now * v / 100 / math.sqrt(252), 0))]
        footer = vix_error or ""
        if FYERS_READY:
            oc, oc_err = fyers_option_chain()
            if oc:
                rows += [("Put/Call OI ratio (PCR)", fmt(oc["pcr"])),
                         ("Call OI / Put OI", f"{fmt(oc['call_oi'], 0)} / {fmt(oc['put_oi'], 0)}"),
                         ("Max call OI strike (resistance)", fmt(oc["max_call_oi_strike"], 0)),
                         ("Max put OI strike (support)", fmt(oc["max_put_oi_strike"], 0))]
            else:
                footer += (" " if footer else "") + oc_err
        else:
            footer += " Option OI and PCR need a free Fyers account (set FYERS_APP_ID and FYERS_ACCESS_TOKEN). Yahoo has no options data."
        panel("Derivatives positioning", "India VIX · options OI · PCR", rows, footer)
    with c3:
        if breadth is not None and not breadth.empty:
            adv = int((breadth["change"] > 0).sum()); dec = int((breadth["change"] < 0).sum())
            rows = [("Advancing / declining", f"<span class='up'>{adv}</span> / <span class='down'>{dec}</span>")]
            for _, b in breadth.sort_values("change", ascending=False).iterrows():
                rows.append((b["symbol"].replace(".NS", ""), f"<span class='{tone(b['change'])}'>{pct(b['change'])}</span>"))
            panel("Banking breadth", "Bank Nifty constituents, change vs previous close", rows,
                  "Constituent list is configurable (ABNTM_BREADTH_SYMBOLS); check NSE for the current index list.")
        else:
            panel("Banking breadth", "HDFC · ICICI · Axis · SBI · Kotak", [], breadth_error or "Choose a live data source.")
    st.markdown("**Session blocks:** 09:15–09:30 · 09:30–10:15 · 10:15–11:30 · 11:30–13:00 · 13:00–14:15 · 14:15–15:30 IST")

# ---- Astro & KP ------------------------------------------------------------
with tabs[1]:
    st.markdown("### Astrology & KP engine")
    if transit is None:
        st.error(f"KP engine unavailable — {astro_error}")
    else:
        moon = next(p for p in transit["planets"] if p["planet"] == "Moon")
        asc = transit["cusps"][0]
        st.markdown(f"**Chart for {moment.strftime('%a %d %b %Y, %I:%M %p')} IST · {place.name} "
                    f"({place.lat:.2f}°N, {place.lon:.2f}°E)** · {ayan} ayanamsa {kp.dms(transit['ayanamsa'])}")
        m1, m2, m3, m4 = st.columns(4)
        with m1: metric("Moon", f"{moon['sign']} {kp.dms(moon['deg_in_sign'])[:6]}", f"{moon['nakshatra']} {moon['pada']} · star {moon['star_lord']} · sub {moon['sub_lord']}")
        with m2: metric("Ascendant", f"{asc['sign']} {kp.dms(asc['deg_in_sign'])[:6]}", f"star {asc['star_lord']} · sub {asc['sub_lord']}")
        with m3: metric("Day lord", rp["lords"]["Day lord"], f"KP day from sunrise {rp['sunrise'].strftime('%I:%M %p') if rp['sunrise'] else '—'}")
        with m4: metric("Ruling planets", " · ".join(dict.fromkeys(rp["lords"].values())), "distinct, in the order listed below")
        st.markdown("**Ruling planets**")
        st.dataframe(pd.DataFrame([rp["lords"]]), hide_index=True)
        st.markdown("**Planets (transit)**")
        st.dataframe(planet_table(transit["planets"]), hide_index=True)
        st.markdown("**Placidus cusps (transit)**")
        st.dataframe(cusp_table(transit["cusps"]), hide_index=True)
        st.markdown("**House significators (transit)**")
        sig = pd.DataFrame(kp.house_significators(transit))
        for col in sig.columns[1:]:
            sig[col] = sig[col].map(lambda xs: ", ".join(xs) or "—")
        st.dataframe(sig, hide_index=True)
        with st.expander(f"Bank Nifty reference chart — {ref_dt.strftime('%d %b %Y, %H:%M')} IST, Mumbai", expanded=False):
            st.dataframe(planet_table(natal["planets"]), hide_index=True)
            st.dataframe(cusp_table(natal["cusps"]), hide_index=True)
        st.caption("Engine: Skyfield with NASA JPL DE421 (valid 1900–2053), mean lunar node, Placidus houses. "
                   "Cross-checked against the Swiss Ephemeris on 300 random charts: planets within 3″, "
                   "cusps within 22″, sub lords 2,700/2,700 identical (tests/test_kp_engine.py).")

# ---- Signals & risk -----------------------------------------------------------
with tabs[2]:
    st.markdown("### Signal and risk monitor")
    st.error("Execution is disabled. No automated orders or trade recommendations are generated by this prototype.")
    natal_sig = {p["planet"]: tuple(p["signifies"]) for p in natal["planets"]} if natal else {}
    with st.expander("Astro rule settings (experimental)", expanded=False):
        st.caption("KP rule used here: each distinct ruling planet scores +1 if, in the Bank Nifty chart, it "
                   "signifies a bullish house and no bearish house, −1 for the reverse. Change the houses to test your own rules.")
        bull = set(st.multiselect("Bullish houses", list(range(1, 13)), default=[2, 6, 10, 11]))
        bear = set(st.multiselect("Bearish houses", list(range(1, 13)), default=[5, 8, 12]))
    comps = []
    if ms and ltp_now:
        if ms["ema20"]: comps.append(("Price vs EMA20", "above" if ltp_now > ms["ema20"] else "below", 1 if ltp_now > ms["ema20"] else -1))
        if ms["ema20"] and ms["ema50"]: comps.append(("EMA20 vs EMA50", "above" if ms["ema20"] > ms["ema50"] else "below", 1 if ms["ema20"] > ms["ema50"] else -1))
        if ms["cpr"]:
            c = ms["cpr"]; v = 1 if ltp_now > c["tc"] else -1 if ltp_now < c["bc"] else 0
            comps.append(("Price vs CPR", "above TC" if v > 0 else "below BC" if v < 0 else "inside CPR", v))
        if ms["or_high"]:
            v = 1 if ltp_now > ms["or_high"] else -1 if ltp_now < ms["or_low"] else 0
            comps.append(("Opening-range break", "up" if v > 0 else "down" if v < 0 else "inside", v))
        if ms["rsi"] is not None:
            v = 1 if ms["rsi"] > 60 else -1 if ms["rsi"] < 40 else 0
            comps.append(("RSI14", f"{ms['rsi']:.1f}", v))
    if breadth is not None and not breadth.empty:
        share = (breadth["change"] > 0).mean()
        comps.append(("Banking breadth", f"{share * 100:.0f}% advancing", 1 if share >= 0.6 else -1 if share <= 0.4 else 0))
    astro_rows = []
    if rp and natal_sig:
        a_score, astro_rows = astro_score(rp["lords"], natal_sig, bull, bear)
        comps.append(("KP ruling planets (experimental)", f"score {a_score:+d}", (a_score > 0) - (a_score < 0)))
    if comps:
        total = sum(v for _, _, v in comps)
        bias = "Bullish bias" if total >= 2 else "Bearish bias" if total <= -2 else "Neutral"
        s1, s2, s3 = st.columns(3)
        with s1: metric("Composite score", f"{total:+d} / {len(comps)}", "sum of the components below")
        with s2: metric("Research bias", f"<span class='{tone(total if abs(total) >= 2 else 0)}'>{bias}</span>", "±2 or more to lean")
        with s3:
            if ms and ms.get("atr14") and ltp_now:
                metric("ATR14 (daily)", fmt(ms["atr14"], 0), f"{ms['atr14'] / ltp_now * 100:.2f}% of price")
        st.dataframe(pd.DataFrame(comps, columns=["Component", "Reading", "Points"]), hide_index=True)
    else:
        st.info("Choose a live data source to compute the technical and breadth components.")
    if astro_rows:
        st.markdown("**KP ruling planets vs the Bank Nifty chart**")
        st.dataframe(pd.DataFrame(astro_rows), hide_index=True)
    if ms and ltp_now:
        st.markdown("**Risk levels**")
        risk = []
        if ms.get("atr14"):
            day_range = float(ms["candles"]["high"].max() - ms["candles"]["low"].min())
            risk.append(("Session range vs ATR14", f"{day_range:,.0f} pts = {day_range / ms['atr14'] * 100:.0f}% of ATR"))
            risk.append(("1×ATR stop distance", f"{ms['atr14']:,.0f} pts"))
        if vix:
            risk.append(("VIX-implied 1-day move (±1σ)", f"{ltp_now * vix[0] / 100 / math.sqrt(252):,.0f} pts"))
        if ms["cpr"]:
            risk.append(("Distance to pivot", f"{ltp_now - ms['cpr']['pivot']:+,.0f} pts"))
        st.dataframe(pd.DataFrame(risk, columns=["Measure", "Value"]), hide_index=True)
    if ENGINE_OK and natal_sig:
        with st.expander("Backtest the astro rule on past sessions"):
            n = st.select_slider("Sessions", [60, 125, 250, 500], value=250)
            if st.button("Run backtest"):
                # Kept until done: an auto-refresh rerun resumes the run instead of dropping it.
                st.session_state["bt_request"] = (n, ayan, tuple(sorted(bull)), tuple(sorted(bear)))
            req = st.session_state.get("bt_request")
            if req:
                with st.spinner("Computing ruling planets at 09:15 IST for each session…"):
                    try:
                        st.session_state["bt"] = astro_backtest(req[0], ref_place, req[1], tuple(sorted(natal_sig.items())),
                                                                req[2], req[3])
                    except Exception as e:
                        st.error(f"Backtest failed: {e}")
                st.session_state.pop("bt_request", None)
            bt = st.session_state.get("bt")
            if bt is not None and not bt.empty:
                called = bt[bt["score"] != 0]
                hits = ((called["score"] > 0) == (called["return_pct"] > 0)).mean() * 100 if len(called) else float("nan")
                base = (bt["return_pct"] > 0).mean() * 100
                b1, b2, b3 = st.columns(3)
                with b1: metric("Hit rate when the rule leans", f"{hits:.1f}%", f"{len(called)} of {len(bt)} sessions")
                with b2: metric("Up-day base rate", f"{base:.1f}%", "what always-bullish would score")
                with b3: metric("Mean return when bullish / bearish",
                                f"{bt.loc[bt.score > 0, 'return_pct'].mean():+.2f}% / {bt.loc[bt.score < 0, 'return_pct'].mean():+.2f}%")
                st.caption("A rule only adds value if its hit rate clearly beats the base rate over many sessions, "
                           "out of sample and after costs.")

# ---- Dasha research -----------------------------------------------------------
with tabs[3]:
    st.markdown("### Mahadasha–Antardasha research")
    if natal is None:
        st.error(f"KP engine unavailable — {astro_error}")
    else:
        yd = kp.YEAR_LENGTHS[year_label]
        moon_lon = next(p for p in natal["planets"] if p["planet"] == "Moon")["longitude"]
        mds = kp.mahadashas(ref_dt, moon_lon, count=12, year_days=yd)
        running = kp.dasha_at(mds, moment)
        if running:
            d1, d2, d3 = st.columns(3)
            with d1: metric("Mahadasha", running["md"]["lord"], f"{running['md']['start']:%d %b %Y} → {running['md']['end']:%d %b %Y}")
            with d2: metric("Antardasha", running["ad"]["lord"], f"{running['ad']['start']:%d %b %Y} → {running['ad']['end']:%d %b %Y}")
            with d3: metric("Pratyantardasha", running["pd"]["lord"], f"{running['pd']['start']:%d %b %Y} → {running['pd']['end']:%d %b %Y}")
        else:
            st.info(f"No running dasha: {moment:%d %b %Y} is outside the dasha table that starts "
                    f"{mds[0]['start']:%d %b %Y}. Turn on 'Use current date & time' to see today's periods.")
        vr = kp.find_antardasha(mds, "Venus", "Rahu")
        st.markdown("**Check against the documented launch dasha**")
        st.dataframe(pd.DataFrame([
            {"Item": "Venus Mahadasha start", "Documented": "June 1995", "Computed": f"{mds[0]['start']:%d %b %Y}",
             "Difference": f"{(mds[0]['start'].date() - date(1995, 6, 15)).days:+d} days vs mid-June" if mds[0]["lord"] == "Venus" else "—"},
            {"Item": "Venus–Rahu end", "Documented": "24 Aug 2005",
             "Computed": f"{vr['end']:%d %b %Y}" if vr else "—",
             "Difference": f"{(vr['end'].date() - date(2005, 8, 24)).days:+d} days" if vr else "—"},
        ]), hide_index=True)
        st.caption(f"Computed from the Moon at {kp.dms(moon_lon % 30)} {kp.lords(moon_lon)['sign']} "
                   f"({kp.lords(moon_lon)['nakshatra']}), {ayan} ayanamsa, {year_label} years. "
                   "A gap of several weeks usually means the documented dates used a different chart time, "
                   "ayanamsa or year length; change them in the sidebar to compare.")
        try:
            hist = yahoo_history()
        except Exception as e:
            hist = None
            st.warning(f"Historical prices unavailable: {e}")
        if hist is not None and not hist.empty:
            ads = [ad for ad in kp.all_antardashas(mds) if ad["end"] > hist.index[0] and ad["start"] < now]
            res = dasha_research(hist, ads, now)
            st.markdown(f"**Bank Nifty by Antardasha** · daily data {hist.index[0]:%d %b %Y} → {hist.index[-1]:%d %b %Y}")
            if not res.empty:
                dirs = (res["Return %"] > 0).astype(int)
                flips = (dirs.diff().abs() == 1).sum()
                r1, r2, r3 = st.columns(3)
                with r1: metric("Antardashas covered", str(len(res)), "partial periods flagged")
                with r2: metric("Up Antardashas", f"{(res['Return %'] > 0).mean() * 100:.0f}%")
                with r3: metric("Reversal rate", f"{flips / max(len(res) - 1, 1) * 100:.0f}%", "direction flips between consecutive periods")
                bars = res.assign(Direction=res["Return %"].map(lambda r: "Up" if r > 0 else "Down"))
                st.altair_chart(alt.Chart(bars).mark_bar().encode(
                    x=alt.X("Period:N", sort=None, title=None, axis=alt.Axis(labelAngle=-45)),
                    y=alt.Y("Return %:Q", title="Return %"),
                    color=alt.Color("Direction:N", scale=alt.Scale(domain=["Up", "Down"], range=["#0a7d3b", "#b42318"]), legend=None),
                    tooltip=["Period", "Start", "End", alt.Tooltip("Return %:Q", format="+.2f")],
                ).properties(height=280), width="stretch")
                st.dataframe(res.style.format({"Return %": "{:+.2f}", "High": "{:,.0f}", "Low": "{:,.0f}",
                                               "Max drawdown %": "{:.2f}", "Volatility % (ann.)": "{:.1f}",
                                               "Up days %": "{:.0f}"}), hide_index=True)
                by_lord = res.groupby(res["Period"].str.split("–").str[1])["Return %"].agg(["count", "mean", "median"])
                st.markdown("**Average return by Antardasha lord**")
                by_lord.index.name = "Antardasha lord"
                st.dataframe(by_lord.rename(columns={"count": "Periods", "mean": "Mean %", "median": "Median %"})
                             .style.format({"Mean %": "{:+.2f}", "Median %": "{:+.2f}"}))
                st.caption("Few periods per lord: treat these averages as descriptive, not predictive.")
        with st.expander("All Mahadashas"):
            st.dataframe(pd.DataFrame([{"Mahadasha": m["lord"], "Start": m["start"].date(), "End": m["end"].date(),
                                        "Years": m["years"]} for m in mds]), hide_index=True)

# ---- Data & sources -------------------------------------------------------------
with tabs[4]:
    st.markdown("### Data sources and provenance")
    st.markdown("- [Yahoo Finance – Bank Nifty (^NSEBANK)](https://finance.yahoo.com/quote/%5ENSEBANK/) — free, unofficial, may be delayed. Quotes, candles, history since Sep 2007, India VIX and constituent prices.")
    st.markdown("- [Fyers API v3 documentation](https://myapi.fyers.in/docsv3) — free; quotes and option chain (OI, PCR). Static IP needed only for order placement.")
    st.markdown("- [Motilal Oswal API portal](https://invest.motilaloswal.com/moAPI)")
    st.markdown("- [Motilal Oswal API documentation](https://invest.motilaloswal.com/moAPI/APIDocumentation/Introduction)")
    st.markdown("- [Skyfield](https://rhodesmill.org/skyfield/) (MIT licence) with [NASA JPL DE421](https://ssd.jpl.nasa.gov/planets/eph_export.html) (public domain) — planet positions for the KP engine.")
    st.markdown("- [NSE Indices historical data](https://www.niftyindices.com/reports/historical-data)")
    st.markdown("- [NSE historical reports](https://www.nseindia.com/static/resources/historical-reports-capital-market-daily-monthly-archives)")
    st.markdown("- [INDstocks API reference](https://documenter.getpostman.com/view/56363899/2sBY4LShyj) — secondary connector subject to account/API entitlement confirmation.")
    st.caption("For Motilal, the Bank Nifty index code must be looked up from Motilal's index master and entered as MOTILAL_BANKNIFTY_INDEX_CODE. Do not guess the code.")
st.divider()
st.caption("ABNTM is an experimental research and decision-support tool, not investment advice. Validate out-of-sample and after all costs before any live trading.")
