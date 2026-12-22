import os
import csv
import json
import datetime
import requests
import yfinance as yf
import pandas as pd
import numpy as np

INITIAL_CAP = 5000.0
STATE_FILE = "bot3_quant_state.json"
SHARED_STATE_FILE = "portfolio_state.json"
JOURNAL_FILE = "trade_journal.csv"

ETFS = [
    "NIFTYBEES.NS", "JUNIORBEES.NS", "BANKBEES.NS", "ITBEES.NS",
    "PHARMABEES.NS", "AUTOBEES.NS", "GOLDBEES.NS", "SILVERBEES.NS",
    "CPSEETF.NS", "INFRABEES.NS", "CONSUMBEES.NS",
]
COMMODITY_ETFS = {"GOLDBEES.NS", "SILVERBEES.NS"}
DEFENSIVE_ETFS = {"GOLDBEES.NS", "SILVERBEES.NS", "PHARMABEES.NS"}


def get_fee(sym):
    return 0.0009 if sym in COMMODITY_ETFS else 0.0010


def log_journal(action, symbol, qty, price, stop_floor, realized_pnl, total_eq):
    file_exists = os.path.exists(JOURNAL_FILE)
    now = datetime.datetime.now()
    with open(JOURNAL_FILE, "a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        if not file_exists:
            writer.writerow([
                "Date", "Time", "Bot", "Action", "Symbol",
                "Qty", "Price_Rs", "EMA50_Floor_Rs", "Realized_PnL_Rs", "Total_Equity_Rs",
            ])
        writer.writerow([
            now.strftime("%Y-%m-%d"),
            now.strftime("%I:%M:%S %p"),
            "Bot3_Quant_Ensemble",
            action,
            symbol or "CASH",
            qty,
            round(price, 2) if price else 0.0,
            round(stop_floor, 2) if stop_floor else 0.0,
            round(realized_pnl, 2),
            round(total_eq, 2),
        ])


def send_telegram(msg):
    token = os.getenv("TELEGRAM_BOT_TOKEN", "")
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "6594630019")
    if not token:
        print("[TELEGRAM] Skipped (TELEGRAM_BOT_TOKEN not set).")
        return
    try:
        url = "https://" + "api.telegram.org" + f"/bot{token}/sendMessage"
        requests.post(url, json={"chat_id": chat_id, "text": msg}, timeout=10)
        print("[TELEGRAM] Bot 3 Quant Ensemble alert sent to your phone!")
    except Exception as e:
        print(f"[TELEGRAM] Failed: {e}")


def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"cash": INITIAL_CAP, "slots": {}}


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
    for sym, pos in state.get("slots", {}).items():
        if pos.get("shares", 0) > 0:
            holdings[sym] = {
                "qty": pos["shares"],
                "avg": round(float(pos["entry"]), 2),
            }

    shared["bots"]["BOT 3 | quant_ensemble"] = {
        "cash": round(float(state["cash"]), 2),
        "holdings": holdings,
    }
    with open(SHARED_STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(shared, f, indent=2)


def run_bot3_quant():
    now_str = datetime.datetime.now().strftime("%d %b %Y, %I:%M %p")
    print(f"=== BOT 3: QUANT ENSEMBLE (MACRO + DONCHIAN + ATR) ({now_str}) ===")
    state = load_state()

    nse = yf.download(ETFS, period="6mo", progress=False)
    close = nse["Close"].dropna(how="all").ffill()
    high = nse["High"].dropna(how="all").ffill()
    low = nse["Low"].dropna(how="all").ffill()

    macro = yf.download(["^GSPC"], period="6mo", progress=False)["Close"].ffill()
    us_risk_on = bool(macro.iloc[-1].item() > macro.ewm(span=50).mean().iloc[-1].item())

    donchian_high = close.shift(1).rolling(20).max().iloc[-1]
    tr = np.maximum(
        high - low,
        np.maximum((high - close.shift(1)).abs(), (low - close.shift(1)).abs()),
    )
    atr14 = tr.rolling(14).mean().iloc[-1]
    mom45 = close.pct_change(45, fill_method=None).iloc[-1]
    latest = close.iloc[-1]

    actions = []

    # 1. Daily 2.8x ATR Trailing Stop Update & Exit
    for sym in list(state["slots"].keys()):
        if pd.notna(latest[sym]) and latest[sym] > 0:
            p = float(latest[sym])
            new_stop = p - (2.8 * float(atr14[sym]))
            state["slots"][sym]["stop"] = max(state["slots"][sym]["stop"], new_stop)
            stop_lvl = state["slots"][sym]["stop"]

            if p < stop_lvl:
                pos = state["slots"][sym]
                sell_val = pos["shares"] * p * (1 - get_fee(sym))
                pnl = sell_val - (pos["shares"] * pos["entry"] * (1 + get_fee(sym)))
                state["cash"] += sell_val
                del state["slots"][sym]
                actions.append(
                    f"ATR STOP EXIT: Sold {pos['shares']} {sym} @ Rs.{p:.2f} "
                    f"(Stop Rs.{stop_lvl:.2f} | PnL: Rs.{pnl:+.2f})"
                )
                log_journal("B3_SELL_ATR_STOP", sym, pos["shares"], p, stop_lvl, pnl, state["cash"])

    # 2. Breakout Entry Scan (up to 2 slots, 50/50 split)
    if len(state["slots"]) < 2:
        cands = []
        for s in ETFS:
            if s in state["slots"] or pd.isna(latest[s]) or pd.isna(donchian_high[s]):
                continue
            is_breakout = float(latest[s]) > float(donchian_high[s]) and float(mom45[s]) > 0.03
            if not us_risk_on and s not in DEFENSIVE_ETFS:
                is_breakout = False
            if is_breakout:
                cands.append(s)

        cands.sort(key=lambda s: float(mom45[s]), reverse=True)
        for best in cands[: (2 - len(state["slots"]))]:
            slots_free = 2 - len(state["slots"])
            alloc = state["cash"] / slots_free
            buy_p = float(latest[best])
            qty = int(alloc // (buy_p * (1 + get_fee(best))))
            if qty > 0:
                state["cash"] -= qty * buy_p * (1 + get_fee(best))
                init_stop = buy_p - (2.8 * float(atr14[best]))
                state["slots"][best] = {"shares": qty, "entry": buy_p, "stop": init_stop}
                tot_now = state["cash"] + sum(
                    state["slots"][k]["shares"] * float(latest[k]) for k in state["slots"]
                )
                actions.append(
                    f"BREAKOUT BUY: {qty} {best} @ Rs.{buy_p:.2f} (ATR Stop: Rs.{init_stop:.2f})"
                )
                log_journal("B3_BUY_BREAKOUT", best, qty, buy_p, init_stop, 0.0, tot_now)

    save_state(state)
    sync_shared_state(state)

    pos_lines = []
    tot_pos_val = 0.0
    for sym, pos in state["slots"].items():
        live_p = float(latest[sym])
        val = pos["shares"] * live_p
        tot_pos_val += val
        pos_lines.append(
            f"- {sym}: {pos['shares']} units | Entry Rs.{pos['entry']:.2f} -> Live Rs.{live_p:.2f} | ATR Stop: Rs.{pos['stop']:.2f}"
        )

    tot_eq = state["cash"] + tot_pos_val
    pnl_pct = ((tot_eq - INITIAL_CAP) / INITIAL_CAP) * 100
    regime_str = "US RISK-ON (All 11 ETFs Eligible)" if us_risk_on else "US RISK-OFF (Gold/Silver/Pharma Only)"
    action_summary = "\n".join(actions) if actions else "No new breakouts/stops today (Holding steady)."

    if not actions:
        log_journal("B3_HOLD_SNAPSHOT", ",".join(state["slots"].keys()) or "CASH", 0, 0.0, 0.0, 0.0, tot_eq)

    report = (
        f"BOT 3: QUANT ENSEMBLE ({now_str})\n"
        f"Regime: {regime_str}\n"
        f"----------------------------------------\n"
        f"{action_summary}\n\n"
        f"Active Holdings:\n"
        + ("\n".join(pos_lines) if pos_lines else "100% Cash (Waiting for 20-day breakout)")
        + f"\n\nCash: Rs.{state['cash']:.2f}\n"
        f"Total Equity: Rs.{tot_eq:.2f} ({pnl_pct:+.2f}%)"
    )
    print(report)
    send_telegram(report)


if __name__ == "__main__":
    run_bot3_quant()
