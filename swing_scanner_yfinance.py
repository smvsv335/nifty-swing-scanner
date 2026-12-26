import os
import json
from datetime import datetime
import requests
import pandas as pd
import numpy as np
import yfinance as yf
import pytz
import warnings
warnings.filterwarnings("ignore")

# ====================== CONFIG ======================
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()

CAPITAL = 20000.0
EMA_FAST = 11                  # Fast Pullback & Profit Lock Exit
EMA_SLOW = 53                  # Main Trend Filter
VWAP_PERIOD = 20               # 20-Day Rolling VWAP
ATR_PERIOD = 14
ATR_SL_MULT = 1.5              # Initial SL = Entry - 1.5 * ATR
VOL_MULT = 1.2                 # Volume >= 1.2x 20-day Avg Volume
PROFIT_LOCK_PCT = 4.0          # If gain >= 4%, activate 11 EMA exit
ACTIVE_TRADE_FILE = "active_trade.json"

IST = pytz.timezone("Asia/Kolkata")
NIFTY_TICKER = "^NSEI"

# 10 Winning Nifty Leaders (.NS for Yahoo Finance)
STOCKS = [
    "ICICIBANK.NS", "AXISBANK.NS", "HDFCBANK.NS", "SBIN.NS",
    "LT.NS", "RELIANCE.NS", "M&M.NS", "TITAN.NS", "BAJFINANCE.NS", "TRENT.NS"
]


def send_telegram(msg):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("⚠️ Telegram secrets set nathi — message fakt console par print thayo che.")
        return
    try:
        url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
        r = requests.post(
            url,
            json={"chat_id": TELEGRAM_CHAT_ID, "text": msg, "parse_mode": "Markdown"},
            timeout=15
        )
        if r.status_code == 200:
            print("✅ Telegram alert successfully mokli didho!")
        else:
            print(f"❌ Telegram Error: {r.status_code} | {r.text}")
    except Exception as e:
        print(f"❌ Telegram Exception: {e}")


def load_active_trade():
    if not os.path.exists(ACTIVE_TRADE_FILE):
        return None
    try:
        with open(ACTIVE_TRADE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) and data.get("stock") else None
    except Exception:
        return None


def save_active_trade(trade):
    with open(ACTIVE_TRADE_FILE, "w", encoding="utf-8") as f:
        json.dump(trade, f, indent=2)


def fetch_daily_df(ticker, period="1y"):
    df = yf.download(ticker, period=period, interval="1d", progress=False, auto_adjust=False)
    if df is None or df.empty:
        return pd.DataFrame()
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df = df.rename(columns={
        "Open": "open", "High": "high", "Low": "low", "Close": "close", "Volume": "volume"
    })
    return df[["open", "high", "low", "close", "volume"]].dropna().reset_index(drop=True)


def add_indicators(df):
    df = df.copy()
    df["ema11"] = df["close"].ewm(span=EMA_FAST, adjust=False).mean()
    df["ema53"] = df["close"].ewm(span=EMA_SLOW, adjust=False).mean()
    df["ema53_prev"] = df["ema53"].shift(5)

    tp = (df["high"] + df["low"] + df["close"]) / 3.0
    tp_vol = tp * df["volume"]
    df["vwap20"] = tp_vol.rolling(VWAP_PERIOD).sum() / df["volume"].rolling(VWAP_PERIOD).sum().replace(0, np.nan)
    df["vol_ma20"] = df["volume"].rolling(20).mean()

    prev_close = df["close"].shift(1)
    tr = pd.concat([
        df["high"] - df["low"],
        (df["high"] - prev_close).abs(),
        (df["low"] - prev_close).abs()
    ], axis=1).max(axis=1)
    df["atr14"] = tr.ewm(alpha=1 / ATR_PERIOD, adjust=False).mean()
    df["prev_high"] = df["high"].shift(1)
    return df


def run_scanner():
    now_str = datetime.now(IST).strftime("%d-%b-%Y %H:%M IST")
    print(f"\n🏆 FINAL SAFE SWING SCANNER (yfinance) | {now_str}")
    print("=" * 72)

    tg_lines = [f"🏆 *Daily Swing Scanner ({datetime.now(IST):%d-%b})*"]

    # ================== 1. CHECK OPEN POSITION (IF ANY) ==================
    active_trade = load_active_trade()
    if active_trade:
        sym = active_trade["stock"].upper()
        ticker = f"{sym}.NS" if not sym.endswith(".NS") else sym
        df = fetch_daily_df(ticker, period="1y")
        if not df.empty and len(df) >= 60:
            df = add_indicators(df)
            row = df.iloc[-1]
            close_p = float(row["close"])
            low_p = float(row["low"])
            high_p = float(row["high"])
            atr = float(row["atr14"])
            ema11 = float(row["ema11"])
            ema53 = float(row["ema53"])

            entry = float(active_trade["entry"])
            qty = int(active_trade["qty"])
            cur_sl = float(active_trade["sl"])
            highest_high = max(float(active_trade.get("highest_high", entry)), high_p)

            # Update Chandelier Trailing SL
            trail_sl = round(highest_high - (ATR_SL_MULT * 1.5 * atr), 2)
            new_sl = max(cur_sl, trail_sl)
            max_gain_pct = ((highest_high - entry) / entry) * 100.0
            cur_pnl = round((close_p - entry) * qty, 2)
            cur_pnl_pct = round(((close_p - entry) / entry) * 100.0, 2)

            active_trade["highest_high"] = round(highest_high, 2)
            active_trade["sl"] = round(new_sl, 2)
            save_active_trade(active_trade)

            exit_reason = None
            if low_p <= new_sl:
                exit_reason = f"ATR Trailing SL Hit (₹{new_sl})"
            elif (max_gain_pct >= PROFIT_LOCK_PCT) and (close_p < ema11):
                exit_reason = f"EMA11 Profit Lock (Close ₹{close_p:.2f} < EMA11 ₹{ema11:.2f})"
            elif close_p < ema53:
                exit_reason = f"EMA53 Trend Exit (Close ₹{close_p:.2f} < EMA53 ₹{ema53:.2f})"

            if exit_reason:
                tg_lines.append(
                    f"\n🚨 *EXIT ALERT: {sym}*\n"
                    f"• Reason: `{exit_reason}`\n"
                    f"• Entry: `₹{entry}` | Close: `₹{close_p:.2f}` | Qty: `{qty}`\n"
                    f"• Approx P&L: `₹{cur_pnl}` (`{cur_pnl_pct:+.2f}%`)\n"
                    f"• _Exit lidha pachhi active_trade.json ma `null` kari dejo._"
                )
            else:
                lock_status = "ACTIVE 🟢" if max_gain_pct >= PROFIT_LOCK_PCT else f"OFF (Need +{PROFIT_LOCK_PCT}%)"
                tg_lines.append(
                    f"\n📌 *OPEN TRADE: {sym} (HOLD)*\n"
                    f"• Entry: `₹{entry}` | CMP: `₹{close_p:.2f}` | Qty: `{qty}`\n"
                    f"• Live P&L: `₹{cur_pnl}` (`{cur_pnl_pct:+.2f}%`)\n"
                    f"• Updated Trail SL: `₹{new_sl}` (Highest: `₹{highest_high:.2f}`)\n"
                    f"• 11 EMA Exit Lock: `{lock_status}` (EMA11: `₹{ema11:.2f}`)"
                )

            msg = "\n".join(tg_lines)
            print("\n" + msg)
            print("=" * 72)
            send_telegram(msg)
            return  # 1 Position at a time rule — skip fresh BUY scan

    # ================== 2. NIFTY 50 MARKET FILTER ==================
    nifty_df = fetch_daily_df(NIFTY_TICKER, period="1y")
    if nifty_df.empty or len(nifty_df) < 60:
        print("❌ Nifty 50 data fetch error.")
        return
    nifty_df["ema53"] = nifty_df["close"].ewm(span=EMA_SLOW, adjust=False).mean()
    n_row = nifty_df.iloc[-1]
    n_bull = float(n_row["close"]) > float(n_row["ema53"])
    n_status = "🟢 BULLISH" if n_bull else "🔴 BEARISH"
    tg_lines.append(f"Nifty 50: `{float(n_row['close']):.2f}` ({n_status})\n")

    # ================== 3. SCAN 10 LEADERS FOR BUY / WATCHLIST ==================
    buy_signals = []
    near_watchlist = []

    for ticker in STOCKS:
        sym = ticker.replace(".NS", "")
        df = fetch_daily_df(ticker, period="1y")
        if df.empty or len(df) < 65:
            continue
        df = add_indicators(df)
        row = df.iloc[-1]
        if pd.isna(row["ema11"]) or pd.isna(row["ema53"]) or pd.isna(row["vwap20"]) or pd.isna(row["atr14"]):
            continue

        close_p = float(row["close"])
        open_p = float(row["open"])
        low_p = float(row["low"])
        ema11 = float(row["ema11"])
        ema53 = float(row["ema53"])
        ema53_prev = float(row["ema53_prev"])
        vwap20 = float(row["vwap20"])
        vol = float(row["volume"])
        vol_ma = float(row["vol_ma20"])
        atr = float(row["atr14"])
        prev_high = float(row["prev_high"])

        trend_ok = (close_p > ema11) and (ema11 > ema53) and (ema53 > ema53_prev)
        near_ema11 = low_p <= ema11 * 1.01
        near_vwap = low_p <= vwap20 * 1.015
        near_ema53 = low_p <= ema53 * 1.02
        pullback_ok = (close_p > vwap20) and (near_ema11 or near_vwap or near_ema53)
        vol_ratio = vol / max(vol_ma, 1.0)
        vol_ok = vol_ratio >= VOL_MULT
        bull_candle = (close_p > open_p) and (close_p > prev_high)

        if n_bull and trend_ok and pullback_ok and vol_ok and bull_candle:
            sl = round(close_p - (ATR_SL_MULT * atr), 2)
            sl_pct = round(((close_p - sl) / close_p) * 100.0, 2)
            qty = int((CAPITAL * 0.98) // close_p)
            if 1.0 <= sl_pct <= 6.0 and qty >= 1:
                buy_signals.append({
                    "Stock": sym,
                    "Entry": round(close_p, 2),
                    "SL": sl,
                    "SL_%": sl_pct,
                    "Qty": qty,
                    "Vol": round(vol_ratio, 2)
                })
        elif trend_ok and (abs(close_p - ema11) / ema11 <= 0.02):
            near_watchlist.append({
                "Stock": sym,
                "Close": round(close_p, 2),
                "EMA11": round(ema11, 2),
                "VWAP20": round(vwap20, 2),
                "Vol": round(vol_ratio, 2)
            })

    if buy_signals:
        buy_signals.sort(key=lambda x: x["Vol"], reverse=True)
        tg_lines.append("🚀 *CONFIRMED BUY SIGNALS:*")
        for r in buy_signals:
            tg_lines.append(
                f"• *{r['Stock']}* | Entry: `₹{r['Entry']}` | SL: `₹{r['SL']}` ({r['SL_%']}%) | Qty: `{r['Qty']}` | Vol: `{r['Vol']}x`"
            )
    else:
        tg_lines.append("ℹ️ Aaje koi Confirmed BUY signal nathi — Cash ma raho.")

    if near_watchlist:
        near_watchlist.sort(key=lambda x: x["Vol"], reverse=True)
        tg_lines.append("\n👀 *WATCHLIST (Near 11 EMA):*")
        for r in near_watchlist:
            tg_lines.append(f"• *{r['Stock']}*: `₹{r['Close']}` (EMA11: `₹{r['EMA11']}` | Vol: `{r['Vol']}x`)")

    msg = "\n".join(tg_lines)
    print("\n" + msg)
    print("=" * 72)
    send_telegram(msg)


if __name__ == "__main__":
    run_scanner()