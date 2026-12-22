import json
import os
import time
from datetime import datetime, timedelta
import pytz
import pandas as pd
import requests
import yfinance as yf

# ================= CONFIGURATION =================
WATCHLIST = [
    "RELIANCE.NS",
    "HDFCBANK.NS",
    "ICICIBANK.NS",
    "INFY.NS",
    "SBIN.NS",
]
BOT_TAG = "[BOT 4 | SCALPER]"
SHARED_STATE_FILE = "portfolio_state.json"

INITIAL_CAPITAL = 25000.0
LEVERAGE = 5.0
RISK_PER_TRADE = 0.01        # Risk 1% (Rs.250) per trade
DAILY_LOSS_LIMIT = 0.02      # Halt entries at -2% (Rs.500) daily loss
RR_RATIO = 2.0               # 1:2 Risk-to-Reward
COOLDOWN_MINUTES = 15        # Wait 15m before re-entering the same stock
POLL_SECONDS = 60
IST = pytz.timezone("Asia/Kolkata")

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "6594630019")
# =================================================

def send_telegram(text: str) -> None:
    if not BOT_TOKEN:
        return
    url = "https://" + "api.telegram.org" + f"/bot{BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": CHAT_ID,
        "text": f"{BOT_TAG}\n{text}",
        "disable_web_page_preview": True,
    }
    try:
        requests.post(url, json=payload, timeout=8)
    except requests.RequestException as exc:
        print(f"Telegram alert failed: {exc}")

def sync_shared_state(capital: float, position: dict | None) -> None:
    shared = {"last_update_id": 0, "bots": {}}
    if os.path.exists(SHARED_STATE_FILE):
        try:
            with open(SHARED_STATE_FILE, "r", encoding="utf-8") as f:
                shared = json.load(f)
        except Exception:
            pass

    shared.setdefault("bots", {})
    holdings = {}
    if position:
        signed_qty = position["qty"] if position["side"] == "LONG" else -position["qty"]
        holdings[position["symbol"]] = {
            "qty": signed_qty,
            "avg": round(float(position["entry"]), 2),
        }

    shared["bots"]["BOT 4 | scalper"] = {
        "cash": round(float(capital), 2),
        "holdings": holdings,
    }
    with open(SHARED_STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(shared, f, indent=2)

class IntradayScalper:
    def __init__(self):
        self.capital = INITIAL_CAPITAL
        self.day_start_capital = INITIAL_CAPITAL
        self.position = None
        self.trades_today = 0
        self.cooldown_until = {}
        self.kill_switch_notified = False
        sync_shared_state(self.capital, self.position)

    def estimate_intraday_charges(self, entry_val: float, exit_val: float) -> float:
        buy_brok = min(20.0, entry_val * 0.0003)
        sell_brok = min(20.0, exit_val * 0.0003)
        statutory = (entry_val + exit_val) * 0.00035
        return round(buy_brok + sell_brok + statutory, 2)

    def fetch_indicators(self, symbol: str):
        df = yf.download(symbol, period="5d", interval="15m", progress=False)
        if df.empty or len(df) < 30:
            return None

        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)

        df.index = df.index.tz_convert(IST)
        today_str = datetime.now(IST).strftime("%Y-%m-%d")
        today_df = df[df.index.strftime("%Y-%m-%d") == today_str].copy()
        if today_df.empty:
            return None

        typical_price = (today_df["High"] + today_df["Low"] + today_df["Close"]) / 3
        vol_sum = today_df["Volume"].cumsum().replace(0, 1)
        today_df["VWAP"] = (typical_price * today_df["Volume"]).cumsum() / vol_sum

        df["EMA20"] = df["Close"].ewm(span=20, adjust=False).mean()
        delta = df["Close"].diff()
        gain = delta.clip(lower=0).rolling(14).mean()
        loss = (-delta.clip(upper=0)).rolling(14).mean()
        rs = gain / loss.replace(0, 1e-9)
        df["RSI"] = 100 - (100 / (1 + rs))

        tr = pd.concat([
            df["High"] - df["Low"],
            (df["High"] - df["Close"].shift()).abs(),
            (df["Low"] - df["Close"].shift()).abs(),
        ], axis=1).max(axis=1)
        df["ATR"] = tr.rolling(14).mean()

        latest = df.iloc[-1]
        return {
            "symbol": symbol,
            "price": float(latest["Close"]),
            "ema20": float(latest["EMA20"]),
            "rsi": float(latest["RSI"]),
            "atr": float(latest["ATR"]),
            "vwap": float(today_df["VWAP"].iloc[-1]),
            "time": df.index[-1],
        }

    def check_exit(self, data: dict, now_ist: datetime) -> None:
        if not self.position:
            return

        pos = self.position
        price = data["price"]
        exit_reason = None

        if now_ist.hour == 15 and now_ist.minute >= 15:
            exit_reason = "EOD_SQUAREOFF"
        elif pos["side"] == "LONG":
            if price <= pos["sl"]:
                exit_reason = "STOP_LOSS"
            elif price >= pos["tp"]:
                exit_reason = "TAKE_PROFIT"
        elif pos["side"] == "SHORT":
            if price >= pos["sl"]:
                exit_reason = "STOP_LOSS"
            elif price <= pos["tp"]:
                exit_reason = "TAKE_PROFIT"

        if exit_reason:
            if pos["side"] == "LONG":
                gross_pnl = (price - pos["entry"]) * pos["qty"]
            else:
                gross_pnl = (pos["entry"] - price) * pos["qty"]

            charges = self.estimate_intraday_charges(
                pos["entry"] * pos["qty"], price * pos["qty"]
            )
            net_pnl = gross_pnl - charges
            self.capital += net_pnl
            self.cooldown_until[pos["symbol"]] = now_ist + timedelta(minutes=COOLDOWN_MINUTES)

            msg = (
                f"EXIT {pos['side']} ({exit_reason}) | {pos['symbol']}\n"
                f"Qty: {pos['qty']} | Exit: Rs.{price:.2f}\n"
                f"Gross: Rs.{gross_pnl:.2f} | Charges: Rs.{charges:.2f}\n"
                f"Net P&L: Rs.{net_pnl:.2f} | Balance: Rs.{self.capital:.2f}"
            )
            print(f"[{now_ist:%H:%M:%S}] {msg.replace(chr(10), ' | ')}")
            send_telegram(msg)
            self.position = None
            sync_shared_state(self.capital, self.position)

    def try_entry(self, data: dict, now_ist: datetime) -> bool:
        if self.position:
            return False

        symbol = data["symbol"]
        if now_ist < self.cooldown_until.get(symbol, now_ist):
            return False

        price = data["price"]
        side = None
        if price > data["vwap"] and price > data["ema20"] and 52 <= data["rsi"] <= 68:
            side = "LONG"
        elif price < data["vwap"] and price < data["ema20"] and 32 <= data["rsi"] <= 48:
            side = "SHORT"

        if not side:
            return False

        sl_dist = max(data["atr"] * 1.2, price * 0.003)
        if side == "LONG":
            sl = round(price - sl_dist, 2)
            tp = round(price + (sl_dist * RR_RATIO), 2)
        else:
            sl = round(price + sl_dist, 2)
            tp = round(price - (sl_dist * RR_RATIO), 2)

        risk_amount = self.capital * RISK_PER_TRADE
        qty_by_risk = int(risk_amount / sl_dist)
        max_qty_by_margin = int((self.capital * LEVERAGE) / price)
        qty = min(qty_by_risk, max_qty_by_margin)

        if qty < 1:
            return False

        self.position = {
            "symbol": symbol,
            "side": side,
            "entry": price,
            "qty": qty,
            "sl": sl,
            "tp": tp,
        }
        self.trades_today += 1
        sync_shared_state(self.capital, self.position)
        action = "BUY" if side == "LONG" else "SELL SHORT"
        msg = (
            f"{action} {qty} {symbol} @ Rs.{price:.2f}\n"
            f"SL: Rs.{sl:.2f} | TP: Rs.{tp:.2f} | Risk: Rs.{risk_amount:.0f}"
        )
        print(f"[{now_ist:%H:%M:%S}] {msg.replace(chr(10), ' | ')}")
        send_telegram(msg)
        return True

    def run(self) -> None:
        symbols_label = ", ".join(s.replace(".NS", "") for s in WATCHLIST)
        start_msg = (
            f"Started LONG/SHORT scan ({len(WATCHLIST)} stocks: {symbols_label})\n"
            f"Paper Capital: Rs.{self.capital:,.2f}"
        )
        print(start_msg.replace("\n", " | "))
        send_telegram(start_msg)

        while True:
            now_ist = datetime.now(IST)
            if now_ist.hour > 15 or (now_ist.hour == 15 and now_ist.minute >= 30):
                day_net = self.capital - self.day_start_capital
                end_msg = (
                    f"Market closed | Trades: {self.trades_today} | "
                    f"Day Net: Rs.{day_net:.2f} | Balance: Rs.{self.capital:.2f}"
                )
                print(end_msg)
                send_telegram(end_msg)
                sync_shared_state(self.capital, self.position)
                break

            if self.position:
                data = self.fetch_indicators(self.position["symbol"])
                if data:
                    self.check_exit(data, now_ist)
            else:
                if (self.day_start_capital - self.capital) >= (self.day_start_capital * DAILY_LOSS_LIMIT):
                    if not self.kill_switch_notified:
                        send_telegram(
                            f"Daily loss limit hit (-2%). Halting entries. Balance: Rs.{self.capital:.2f}"
                        )
                        self.kill_switch_notified = True
                else:
                    in_window = (
                        (now_ist.hour == 9 and now_ist.minute >= 30)
                        or (10 <= now_ist.hour <= 13)
                        or (now_ist.hour == 14 and now_ist.minute <= 45)
                    )
                    if in_window:
                        for symbol in WATCHLIST:
                            data = self.fetch_indicators(symbol)
                            if data and self.try_entry(data, now_ist):
                                break

            time.sleep(POLL_SECONDS)

if __name__ == "__main__":
        IntradayScalper().run()
