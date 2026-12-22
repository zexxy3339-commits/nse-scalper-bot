import os
import json
import csv
import urllib.request
import urllib.parse
from datetime import datetime
import yfinance as yf
import pandas as pd

TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "6594630019")

STATE_FILE = "paper_portfolio.json"
SHARED_STATE_FILE = "portfolio_state.json"
LOG_FILE = "paper_trades.csv"
EQUITY_FILE = "equity_curve.csv"
INITIAL_CAP = 10000.0
COST = 0.0025
ETFS = [
    "NIFTYBEES.NS",
    "JUNIORBEES.NS",
    "BANKBEES.NS",
    "ITBEES.NS",
    "PHARMABEES.NS",
    "AUTOBEES.NS",
    "GOLDBEES.NS",
    "SILVERBEES.NS",
]


def send_telegram(msg):
    if not TELEGRAM_TOKEN:
        print("[TELEGRAM] Skipped (TELEGRAM_BOT_TOKEN not set).")
        return
    try:
        url = "https://" + "api.telegram.org" + f"/bot{TELEGRAM_TOKEN}/sendMessage"
        data = urllib.parse.urlencode({"chat_id": TELEGRAM_CHAT_ID, "text": msg}).encode("utf-8")
        urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=10)
        print("[TELEGRAM] Alert sent to your phone!")
    except Exception as e:
        print(f"[TELEGRAM ERROR] {e}")


def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {
        "cash": INITIAL_CAP,
        "held_etf": None,
        "shares": 0,
        "entry_price": 0.0,
        "last_rebalance_month": None,
    }


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)


def sync_shared_state(state):
    shared = {"last_update_id": 0, "bots": {}}
    if os.path.exists(SHARED_STATE_FILE):
        try:
            with open(SHARED_STATE_FILE, "r", encoding="utf-8") as f:
                shared = json.load(f)
        except Exception:
            pass

    shared.setdefault("bots", {})
    holdings = {}
    if state.get("held_etf") and state.get("shares", 0) > 0:
        holdings[state["held_etf"]] = {
            "qty": state["shares"],
            "avg": state["entry_price"],
        }

    shared["bots"]["BOT 1 | paper_trader"] = {
        "cash": round(float(state["cash"]), 2),
        "holdings": holdings,
    }
    with open(SHARED_STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(shared, f, indent=2)


def log_trade(action, symbol, price, shares, pnl=0.0, reason=""):
    exists = os.path.exists(LOG_FILE)
    with open(LOG_FILE, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if not exists:
            w.writerow(["Timestamp", "Action", "Symbol", "Price", "Shares", "Net_PnL", "Reason"])
        w.writerow([
            datetime.now().strftime("%Y-%m-%d %H:%M"),
            action,
            symbol,
            round(price, 2),
            shares,
            round(pnl, 2),
            reason,
        ])


def log_equity(total_eq, held_etf):
    exists = os.path.exists(EQUITY_FILE)
    with open(EQUITY_FILE, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if not exists:
            w.writerow(["Date", "Total_Equity", "Net_Return_Pct", "Holding"])
        ret_pct = ((total_eq - INITIAL_CAP) / INITIAL_CAP) * 100
        w.writerow([
            datetime.now().strftime("%Y-%m-%d %H:%M"),
            round(total_eq, 2),
            round(ret_pct, 2),
            held_etf or "CASH",
        ])


print("=== STAGE 4: AUTOMATED DAILY MONITOR + TELEGRAM ALERTS ===")
closes = {}
for e in ETFS:
    df = yf.download(e, period="6mo", interval="1d", progress=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    if not df.empty:
        closes[e] = df["Close"]

px = pd.DataFrame(closes).ffill().dropna()
ema50 = px.ewm(span=50, adjust=False).mean().iloc[-1]
mom = ((px.pct_change(21) + px.pct_change(63)) / 2).iloc[-1].sort_values(ascending=False)
latest_px = px.iloc[-1]

state = load_state()
current_month = datetime.now().strftime("%Y-%m")
trade_events = []

# 1. Daily Mid-Month Crash-Protection Check
if state["held_etf"] and state["held_etf"] != "GOLDBEES.NS":
    held = state["held_etf"]
    if float(latest_px[held]) < float(ema50[held]):
        sell_px = float(latest_px[held])
        net_proceeds = (state["shares"] * sell_px) * (1 - COST / 2)
        pnl = net_proceeds - (state["shares"] * state["entry_price"])
        state["cash"] += net_proceeds
        log_trade("SELL", held, sell_px, state["shares"], pnl, "DAILY_EMA50_CRASH_STOP")
        trade_events.append(
            f"CRASH STOP SELL: {state['shares']} {held} @ Rs.{sell_px:.2f} (PnL: Rs.{pnl:+.2f})"
        )
        state["held_etf"] = None
        state["shares"] = 0
        state["entry_price"] = 0.0
        save_state(state)

# 2. Monthly Rotation Check
best_etf = mom.idxmax()
if mom[best_etf] <= 0:
    best_etf = "GOLDBEES.NS"

if state["last_rebalance_month"] != current_month:
    if best_etf != state["held_etf"]:
        if state["held_etf"] and state["shares"] > 0:
            old_etf = state["held_etf"]
            sell_px = float(latest_px[old_etf])
            net_proceeds = (state["shares"] * sell_px) * (1 - COST / 2)
            pnl = net_proceeds - (state["shares"] * state["entry_price"])
            state["cash"] += net_proceeds
            log_trade("SELL", old_etf, sell_px, state["shares"], pnl, "MONTHLY_ROTATION_OUT")
            trade_events.append(
                f"ROTATION SELL: {state['shares']} {old_etf} @ Rs.{sell_px:.2f} (PnL: Rs.{pnl:+.2f})"
            )
            state["held_etf"] = None
            state["shares"] = 0

        buy_px = float(latest_px[best_etf])
        shares = int((state["cash"] * 0.995) // buy_px)
        if shares > 0:
            state["cash"] -= shares * buy_px * (1 + COST / 2)
            state["held_etf"] = best_etf
            state["shares"] = shares
            state["entry_price"] = round(buy_px, 2)
            log_trade("BUY", best_etf, buy_px, shares, 0.0, f"TOP_MOMENTUM_{mom[best_etf]*100:.2f}%")
            trade_events.append(f"ROTATION BUY: {shares} {best_etf} @ Rs.{buy_px:.2f}")
    state["last_rebalance_month"] = current_month
    save_state(state)

sync_shared_state(state)

h = state["held_etf"]
held_val = (state["shares"] * float(latest_px[h])) if h else 0.0
total_eq = state["cash"] + held_val
ret_pct = ((total_eq - INITIAL_CAP) / INITIAL_CAP) * 100
log_equity(total_eq, h)

event_text = "\n".join(trade_events) if trade_events else "No new trades today (Holding steady)."
if h:
    pos_text = (
        f"Holding: {h} ({state['shares']} units)\n"
        f"Entry: Rs.{state['entry_price']:.2f} | Live: Rs.{float(latest_px[h]):.2f}\n"
        f"50-EMA Floor: Rs.{float(ema50[h]):.2f}"
    )
else:
    pos_text = f"Holding: CASH (Crash Protection Active)\nCash Balance: Rs.{state['cash']:,.2f}"

report = (
    f"NSE Paper Bot Update ({datetime.now().strftime('%d %b %Y, %I:%M %p')})\n"
    f"----------------------------\n"
    f"{event_text}\n\n"
    f"{pos_text}\n"
    f"Total Equity: Rs.{total_eq:,.2f} ({ret_pct:+.2f}%)"
)

print("\n" + report)
send_telegram(report)
