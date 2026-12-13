# ABNTM — Astro Bank Nifty Trading Model dashboard

## Selected configuration
Default market data: Yahoo Finance (free, no account). Broker feeds: Fyers, Motilal Oswal.
Secondary option: INDstocks/INDmoney, subject to account access and terms.
Use case: open to everyone; cross-platform, permissively licensed dependencies.
Access target: responsive web dashboard for laptop and mobile.
Trading execution: deliberately disabled.

## What is included
- Streamlit dashboard with a mobile-friendly layout and automatic 5/10/30/60-second refresh.
- **Daily cockpit**: Bank Nifty quote, 1-minute intraday chart with EMA20/50, opening range, CPR (from the previous session), RSI14, India VIX with implied daily move, and banking breadth across the index constituents.
- **Astro & KP**: a working KP engine. Planet positions with sign, nakshatra, star / sub / sub-sub lords, Placidus cusps, four-level house significators and KP ruling planets (KP day from sunrise). Uses today's date and time by default; pick any date from 1900 to 2053 in the sidebar.
- **Signals & risk**: a transparent component score (trend, CPR, opening range, RSI, breadth, and an experimental KP ruling-planet rule you can configure), ATR and VIX risk levels, and a backtest of the astro rule against the up-day base rate.
- **Dasha research**: Vimshottari Mahadasha / Antardasha / Pratyantardasha for the Bank Nifty reference chart (15 Sep 2003, 09:55 IST, Mumbai), a check against the documented launch dasha, and Bank Nifty return, range, drawdown and volatility for every Antardasha since Sep 2007.
- Quote adapters for Yahoo Finance (free), Fyers (free account; also option-chain OI and PCR) and Motilal Oswal.
- Local SQLite quote snapshot storage. No credentials embedded. Trading execution is deliberately disabled.

## Setup
1. Python 3.10 or newer (Windows, macOS or Linux). Every dependency installs from pre-built wheels; no compiler needed.
2. `python -m venv .venv`, activate it, then `pip install -r requirements.txt`.
3. Optional: copy `.env.example` to `.env` and add broker settings. Yahoo Finance needs none.
4. Run `streamlit run app.py`. The first run downloads NASA JPL's DE421 planet file (17 MB) into `data/`.

To deploy for others, Streamlit Community Cloud or any host that runs Python works; point it at `app.py`.

## KP engine
`kp_engine.py` is plain Python with no Streamlit code, so it can be reused or tested on its own.
- Astronomy: [Skyfield](https://rhodesmill.org/skyfield/) (MIT licence) with JPL DE421 (public domain, 1900–2053).
- Ayanamsa: KP (Krishnamurti) by default, Lahiri optional. Mean lunar node. Placidus houses.
- Civil time is treated as UT1, the usual astrological convention.
- Accuracy: `python tests/test_kp_engine.py` (needs `pip install -r requirements-dev.txt`) compares 300 random charts with the Swiss Ephemeris. Current result: planets within 3″, cusps within 22″, and 2,700 of 2,700 sub lords identical. The smallest KP sub is 40′ wide.
- The Swiss Ephemeris is only a test dependency. It is AGPL-licensed, so it is kept out of the app itself.

## Known limits
- Yahoo Finance is unofficial and may be delayed; its daily Bank Nifty history starts 17 Sep 2007, so earlier dashas are not researched. Check Yahoo's terms before running a public deployment with many users.
- The free index feed has no volume, so VWAP is shown as n/a.
- Options OI and PCR need a Fyers account; Yahoo has no options data. The Fyers option-chain adapter has not been tested against a live account.
- The breadth list is today's constituents (configurable with `ABNTM_BREADTH_SYMBOLS`). Do not use it to backfill historical breadth.
- The astro rule is experimental. On the last 250 sessions it scored a 50.0% hit rate against a 50.0% up-day base rate, i.e. no edge as configured.

## Data sources (pick in the sidebar)
| Source | Cost | Account / keys | Static IP | Notes |
|---|---|---|---|---|
| Yahoo Finance (default) | Free | None | Not needed | Unofficial; may be delayed. Includes 1-minute intraday chart. |
| Fyers API | Free | Fyers account, `FYERS_APP_ID`, `FYERS_ACCESS_TOKEN` | Not needed for data APIs (Fyers: static IP only for order placement) | Access token must be regenerated daily. |
| Motilal Oswal API | Free with account | 8 `MOTILAL_*` settings | Check with Motilal | Original connector. |

SEBI's April 2026 retail-algo rules require a whitelisted static IP for API **order placement**. This app is read-only and never places orders.

Settings go in a local `.env` file (copied from `.env.example`); the app loads it automatically. The sidebar "Settings status" shows ✅/❌ per setting without revealing values.

## Important integration notes
- The current adapter calls Motilal's documented `getindexltpdata` REST endpoint. It is a periodic quote snapshot, not tick streaming.
- Motilal's API docs state authentication headers and show that access tokens expire at 6 AM. A robust production build must implement the supported login/token renewal flow securely and handle OTP/TOTP; this starter intentionally does not store passwords or TOTP secrets.
- For real-time intraday updates, implement Motilal's documented WebSocket Broadcast, including auth validation, index registration, heartbeat, reconnect, stale-feed detection and local timestamping.
- Add instrument-master mapping for Bank Nifty constituents and NSEFO futures/options. Confirm all security codes against current broker master files.
- Confirm the broker's API subscription, permissions, terms and rate limits directly with Motilal Oswal before deployment.
- INDstocks/INDmoney API reference lists snapshot quotes, OHLCV historical candles and WebSocket price feed. Confirm access, static-IP requirements, entitlement and legal data usage with INDmoney before enabling a second connector.

## Research/data integrity
Use NSE Indices official historical index OHLC for Bank Nifty daily price history. For derivatives, preserve contract-level expiry, strike, option type, lot size, OI, volume, IV/Greeks and timestamps from an authorised source. Keep raw files immutable; record source, download time, timezone, instrument ID and checksum. Never use current constituent membership to backfill past breadth without historical constituent/weight data.

## Next production milestones
1. Validate Motilal API credentials and retrieve the Bank Nifty index quote.
2. Add WebSocket stream and constituent instrument map.
3. Add historical OHLCV ingestion and derivatives data.
4. ~~Integrate the KP engine~~ (done). Reconcile its output with the user's astrology software.
5. Backtest Dasha/transit/KP signals against technical-only baseline with walk-forward tests.
6. Add paper-trade journal and daily report. Keep order execution disabled until user explicitly requests and approves a separately reviewed implementation.
