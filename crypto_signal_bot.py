import os
import urllib.parse
from datetime import datetime
import ccxt
import feedparser
import numpy as np
import pandas as pd
import requests
from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer

# ================= CONFIGURATION =================
EXCHANGE_ID = "binance"
SYMBOL = "BTC/USDT"
NEWS_QUERY = "Bitcoin crypto"
TIMEFRAME = "4h"

# Micro-Capital Settings
TRADE_BUDGET_INR = 200.0
LEVERAGE = 2

# Strategy Parameters (v2 Backtest)
BREAKOUT_LEN = 20
TRAIL_ATR_MULT = 2.5

# GitHub Secrets madhun token gheto
TELEGRAM_BOT_TOKEN = os.environ.get("9069151101:AAHog01c7KmToIMn1CfupzOJkcAg1E-MS9A", "")
TELEGRAM_CHAT_ID = "988328585"
# =================================================

exchange = getattr(ccxt, EXCHANGE_ID)({"enableRateLimit": True})
analyzer = SentimentIntensityAnalyzer()


def send_telegram(message: str):
    if not TELEGRAM_BOT_TOKEN:
        print("Error: TELEGRAM_BOT_TOKEN secret not found!")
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


def run_once():
    df = fetch_and_prepare(SYMBOL, TIMEFRAME)
    last = df.iloc[-2]  # Last CLOSED 4h candle

    price = float(last["close"])
    ema200 = float(last["ema200"])
    high_20 = float(last["high_20"])
    low_20 = float(last["low_20"])
    atr = float(last["atr"])

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S UTC")
    print(f"[{now_str}] {SYMBOL} ${price:,.2f} | EMA200: ${ema200:,.2f} | High20: ${high_20:,.2f} | Low20: ${low_20:,.2f}")

    signal = None
    if price > ema200 and price > high_20:
        signal = "LONG"
        stop = price - (atr * TRAIL_ATR_MULT)
    elif price < ema200 and price < low_20:
        signal = "SHORT"
        stop = price + (atr * TRAIL_ATR_MULT)

    if not signal:
        print("Status: WAITING (No breakout on last closed candle).")
        return

    news_score, headline = get_news_sentiment(NEWS_QUERY)

    if (signal == "LONG" and news_score <= -0.25) or (signal == "SHORT" and news_score >= 0.25):
        send_telegram(
            f"⚠️ *SIGNAL BLOCKED BY NEWS — {SYMBOL} ({signal})*\n"
            f"• News Score: `{news_score:+.2f}`\n"
            f"• Headline: {headline}"
        )
        print(f"Blocked by news: {news_score}")
        return

    sl_dist_pct = abs(price - stop) / price
    max_loss_inr = TRADE_BUDGET_INR * LEVERAGE * sl_dist_pct
    icon = "🟢" if signal == "LONG" else "🔴"

    send_telegram(
        f"{icon} *NEW {signal} SIGNAL — {SYMBOL}* (`{TIMEFRAME}`)\n"
        f"• *Entry Price:* `${price:,.2f}`\n"
        f"• *Initial Stop-Loss:* `${stop:,.2f}` ({sl_dist_pct*100:.1f}% away)\n"
        f"• *Order Setup:* ₹{TRADE_BUDGET_INR:.0f} margin @ `{LEVERAGE}x` Isolated\n"
        f"• *Est. Max Loss if SL hits:* `-₹{max_loss_inr:.1f}`\n"
        f"• *News Score:* `{news_score:+.2f}`\n"
        f"• *Top News:* {headline}"
    )
    print(f"Alert sent: {signal}")


if __name__ == "__main__":
    run_once()
