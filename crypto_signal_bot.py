import json
import os
import time
import urllib.parse
from datetime import datetime
import ccxt
import feedparser
import numpy as np
import pandas as pd
import requests
from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer

# ================= CONFIGURATION =================
EXCHANGE_ID = "binance"          # Public price feed (no API key needed)
SYMBOL = "BTC/USDT"
NEWS_QUERY = "Bitcoin crypto"
TIMEFRAME = "4h"                 # Winning v2 timeframe
CHECK_INTERVAL_SEC = 900         # Check every 15 minutes

# Your Micro-Capital Settings
TRADE_BUDGET_INR = 200.0         # Your margin per trade (₹100 to ₹200)
LEVERAGE = 2                     # Keep at 1 or 2 MAX (Isolated Margin)

# Strategy Parameters (Matched to v2 Backtest)
BREAKOUT_LEN = 20
TRAIL_ATR_MULT = 2.5

# Telegram Credentials (Paste your Bot Token below)
TELEGRAM_BOT_TOKEN = "9069151101:AAHog01c7KmToIMn1CfupzOJkcAg1E-MS9A"
TELEGRAM_CHAT_ID = "988328585"

STATE_FILE = "trade_state.json"
# =================================================

exchange = getattr(ccxt, EXCHANGE_ID)({"enableRateLimit": True})
analyzer = SentimentIntensityAnalyzer()


def load_state() -> dict | None:
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r") as f:
                return json.load(f)
        except Exception:
            return None
    return None


def save_state(state: dict | None):
    if state is None:
        if os.path.exists(STATE_FILE):
            os.remove(STATE_FILE)
    else:
        with open(STATE_FILE, "w") as f:
            json.dump(state, f, indent=2)


def send_telegram(message: str):
    if not TELEGRAM_BOT_TOKEN or TELEGRAM_BOT_TOKEN == "YOUR_BOT_TOKEN_HERE":
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    try:
        requests.post(
            url,
            json={"chat_id": TELEGRAM_CHAT_ID, "text": message, "parse_mode": "Markdown"},
            timeout=10,
        )
    except Exception as e:
        print(f"Telegram error: {e}")


def fetch_and_prepare(symbol: str, timeframe: str) -> pd.DataFrame:
    raw = exchange.fetch_ohlcv(symbol, timeframe=timeframe, limit=250)
    df = pd.DataFrame(raw, columns=["timestamp", "open", "high", "low", "close", "volume"])
    df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms")

    df["ema200"] = df["close"].ewm(span=200, adjust=False).mean()
    df["high_20"] = df["high"].rolling(BREAKOUT_LEN).max().shift(1)
    df["low_20"] = df["low"].rolling(BREAKOUT_LEN).min().shift(1)

    hl = df["high"] - df["low"]
    hc = (df["high"] - df["close"].shift()).abs()
    lc = (df["low"] - df["close"].shift()).abs()
    tr = pd.concat([hl, hc, lc], axis=1).max(axis=1)
    df["atr"] = tr.ewm(alpha=1 / 14, min_periods=14, adjust=False).mean()
    return df


def get_news_sentiment(query: str, max_headlines: int = 10) -> tuple[float, str]:
    encoded_q = urllib.parse.quote(f"{query} when:1d")
    rss_url = f"https://news.google.com/rss/search?q={encoded_q}&hl=en-US&gl=US&ceid=US:en"
    feed = feedparser.parse(rss_url)
    if not feed.entries:
        return 0.0, "No recent headlines"
    scores = [analyzer.polarity_scores(e.title)["compound"] for e in feed.entries[:max_headlines]]
    return round(float(np.mean(scores)), 3), feed.entries[0].title


def run_scanner():
    print(f"Starting v2 Micro-Capital Scanner ({SYMBOL} | {TIMEFRAME} | Budget: ₹{TRADE_BUDGET_INR:.0f} @ {LEVERAGE}x)\n")
    send_telegram(
        f"🚀 *v2 Micro-Capital Bot Started*\n"
        f"• Pair: `{SYMBOL}` (`{TIMEFRAME}`)\n"
        f"• Budget: `₹{TRADE_BUDGET_INR:.0f}` | Leverage: `{LEVERAGE}x` (Isolated)\n"
        f"• Strategy: 200 EMA + 20-Candle Breakout + 2.5x ATR Trail"
    )

    last_processed_candle = None

    while True:
        try:
            df = fetch_and_prepare(SYMBOL, TIMEFRAME)
            # Last CLOSED 4h candle
            last = df.iloc[-2]
            candle_time = str(last["timestamp"])
            price = float(last["close"])
            ema200 = float(last["ema200"])
            high_20 = float(last["high_20"])
            low_20 = float(last["low_20"])
            atr = float(last["atr"])

            state = load_state()
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            status = f"OPEN {state['side']} (SL: ${state['stop']:,.2f})" if state else "WAITING"
            print(f"[{now_str}] {SYMBOL} ${price:,.2f} | EMA200: ${ema200:,.2f} | Status: {status}")

            # Only evaluate trade actions once per closed 4h candle
            if candle_time != last_processed_candle:
                last_processed_candle = candle_time

                # --- CASE 1: MANAGE OPEN TRADE ---
                if state is not None:
                    side = state["side"]
                    entry = state["entry"]
                    stop = state["stop"]

                    hit_sl = (side == "LONG" and float(last["low"]) <= stop) or (
                        side == "SHORT" and float(last["high"]) >= stop
                    )

                    if hit_sl:
                        pct_move = ((stop - entry) / entry) if side == "LONG" else ((entry - stop) / entry)
                        est_pnl_inr = TRADE_BUDGET_INR * LEVERAGE * pct_move
                        icon = "✅" if est_pnl_inr >= 0 else "🛑"
                        send_telegram(
                            f"{icon} *TRADE CLOSED — {SYMBOL} ({side})*\n"
                            f"• Entry: `${entry:,.2f}` → Exit (SL): `${stop:,.2f}`\n"
                            f"• Est. P&L (on ₹{TRADE_BUDGET_INR:.0f} @ {LEVERAGE}x): `{est_pnl_inr:+.1f} INR`"
                        )
                        save_state(None)
                    else:
                        new_stop = (
                            max(stop, price - atr * TRAIL_ATR_MULT)
                            if side == "LONG"
                            else min(stop, price + atr * TRAIL_ATR_MULT)
                        )
                        # Alert only if trailing stop improved by at least 0.3%
                        if abs(new_stop - stop) / stop >= 0.003:
                            state["stop"] = round(new_stop, 2)
                            save_state(state)
                            send_telegram(
                                f"🔄 *MOVE TRAILING STOP — {SYMBOL} ({side})*\n"
                                f"• Current Price: `${price:,.2f}`\n"
                                f"• New Stop-Loss: `${new_stop:,.2f}` (Old: `${stop:,.2f}`)"
                            )

                # --- CASE 2: LOOK FOR NEW BREAKOUT ENTRY ---
                else:
                    signal = None
                    if price > ema200 and price > high_20:
                        signal = "LONG"
                        stop = price - (atr * TRAIL_ATR_MULT)
                    elif price < ema200 and price < low_20:
                        signal = "SHORT"
                        stop = price + (atr * TRAIL_ATR_MULT)

                    if signal:
                        news_score, headline = get_news_sentiment(NEWS_QUERY)

                        # News Shock Filter
                        if (signal == "LONG" and news_score <= -0.25) or (
                            signal == "SHORT" and news_score >= 0.25
                        ):
                            send_telegram(
                                f"⚠️ *SIGNAL BLOCKED BY NEWS — {SYMBOL} ({signal})*\n"
                                f"• News Score: `{news_score:+.2f}`\n"
                                f"• Headline: {headline}"
                            )
                        else:
                            sl_dist_pct = abs(price - stop) / price
                            max_loss_inr = TRADE_BUDGET_INR * LEVERAGE * sl_dist_pct
                            icon = "🟢" if signal == "LONG" else "🔴"

                            save_state({"side": signal, "entry": round(price, 2), "stop": round(stop, 2)})
                            send_telegram(
                                f"{icon} *NEW {signal} SIGNAL — {SYMBOL}* (`{TIMEFRAME}`)\n"
                                f"• *Entry Price:* `${price:,.2f}`\n"
                                f"• *Initial Stop-Loss:* `${stop:,.2f}` ({sl_dist_pct*100:.1f}% away)\n"
                                f"• *Order Setup:* ₹{TRADE_BUDGET_INR:.0f} margin @ `{LEVERAGE}x` Isolated\n"
                                f"• *Est. Max Loss if SL hits:* `-₹{max_loss_inr:.1f}`\n"
                                f"• *News Score:* `{news_score:+.2f}`\n"
                                f"• *Top News:* {headline}"
                            )

        except Exception as e:
            print(f"Scan error: {e}")

        time.sleep(CHECK_INTERVAL_SEC)


if __name__ == "__main__":
    run_scanner()