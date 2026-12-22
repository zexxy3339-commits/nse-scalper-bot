import os
import csv
import json
import datetime
import requests
import yfinance as yf
import pandas as pd

INITIAL_CAP = 6000.0
W1, W2 = 0.60, 0.40
STATE_FILE = "v3_portfolio_state.json"
SHARED_STATE_FILE = "portfolio_state.json"
JOURNAL_FILE = "trade_journal.csv"

ETFS_11 = [
    "NIFTYBEES.NS", "JUNIORBEES.NS", "BANKBEES.NS", "ITBEES.NS",
    "PHARMABEES.NS", "AUTOBEES.NS", "GOLDBEES.NS", "SILVERBEES.NS",
    "CPSEETF.NS", "INFRABEES.NS", "CONSUMBEES.NS",
]
COMMODITY_ETFS = {"GOLDBEES.NS", "SILVERBEES.NS"}
SAFE_HAVEN = "LIQUIDBEES.NS"


def get_fee(sym):
    if sym == SAFE_HAVEN:
        return 0.0005
    return 0.0009 if sym in COMMODITY_ETFS else 0.0010


def log_journal(action, symbol, qty, price, ema50_floor, realized_pnl, total_eq):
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
            "V3_60_40_Core",
            action,
            symbol or "CASH",
            qty,
            round(price, 2) if price else 0.0,
            round(ema50_floor, 2) if ema50_floor else 0.0,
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
        print("[TELEGRAM] V3 Core alert sent to your phone!")
    except Exception as e:
        print(f"[TELEGRAM] Failed: {e}")


def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {
        "cash": INITIAL_CAP,
        "slots": {},
        "liquid_shares": 0,
        "liquid_entry": 0.0,
        "last_rebalance": None,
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
    for sym, pos in state.get("slots", {}).items():
        if pos.get("shares", 0) > 0:
            holdings[sym] = {
                "qty": pos["shares"],
                "avg": round(float(pos["entry_price"]), 2),
            }
    if state.get("liquid_shares", 0) > 0:
        holdings[SAFE_HAVEN] = {
            "qty": state["liquid_shares"],
            "avg": round(float(state["liquid_entry"]), 2),
        }

    shared["bots"]["BOT 2 | v3_portfolio"] = {
        "cash": round(float(state["cash"]), 2),
        "holdings": holdings,
    }
    with open(SHARED_STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(shared, f, indent=2)


def run_v3_bot():
    now_str = datetime.datetime.now().strftime("%d %b %Y, %I:%M %p")
    print(f"=== V3 UNIFIED 60/40 CORE BOT ({now_str}) ===")
    state = load_state()

    all_tickers = ETFS_11 + [SAFE_HAVEN]
    data = yf.download(all_tickers, period="1y", progress=False)["Close"].dropna(how="all").ffill()
    latest = data.iloc[-1]
    ema50 = data.ewm(span=50, adjust=False).mean().iloc[-1]
    ema200 = data.ewm(span=200, adjust=False).mean().iloc[-1]
    ret60 = data.pct_change(60, fill_method=None).iloc[-1]
    ret90 = data.pct_change(90, fill_method=None).iloc[-1]
    score = (0.5 * ret60) + (0.5 * ret90)

    actions = []

    # 1. Daily 50-EMA stop-loss check per active slot (28-day delayed re-entry preserved)
    for sym in list(state["slots"].keys()):
        if pd.notna(latest[sym]) and latest[sym] < ema50[sym]:
            pos = state["slots"][sym]
            sell_p = float(latest[sym])
            sell_val = pos["shares"] * sell_p * (1 - get_fee(sym))
            cost_basis = pos["shares"] * pos["entry_price"] * (1 + get_fee(sym))
            pnl = sell_val - cost_basis
            state["cash"] += sell_val
            del state["slots"][sym]
            actions.append(f"STOP-LOSS EXIT: Sold {pos['shares']} {sym} @ Rs.{sell_p:.2f} (PnL: Rs.{pnl:+.2f})")
            log_journal("V3_SELL_STOPLOSS", sym, pos["shares"], sell_p, float(ema50[sym]), pnl, state["cash"])

    # 2. Monthly Rebalance Check (every 28 calendar days or first run)
    today_date = datetime.date.today()
    should_rebalance = (
        state["last_rebalance"] is None
        or (today_date - datetime.date.fromisoformat(state["last_rebalance"])).days >= 28
    )

    if should_rebalance:
        if state["liquid_shares"] > 0 and pd.notna(latest[SAFE_HAVEN]):
            liq_p = float(latest[SAFE_HAVEN])
            liq_val = state["liquid_shares"] * liq_p * (1 - get_fee(SAFE_HAVEN))
            liq_pnl = liq_val - (state["liquid_shares"] * state["liquid_entry"] * (1 + get_fee(SAFE_HAVEN)))
            state["cash"] += liq_val
            log_journal("V3_SELL_LIQUID", SAFE_HAVEN, state["liquid_shares"], liq_p, 0.0, liq_pnl, state["cash"])
            state["liquid_shares"] = 0
            state["liquid_entry"] = 0.0

        valid = score[ETFS_11].dropna()
        cands = [
            s for s in valid.index
            if pd.notna(latest[s]) and latest[s] > ema50[s] and latest[s] > ema200[s] and valid[s] > 0
        ]
        cands.sort(key=lambda s: valid[s], reverse=True)
        top2 = cands[:2]

        for sym in list(state["slots"].keys()):
            if sym not in top2 and pd.notna(latest[sym]):
                pos = state["slots"][sym]
                sell_p = float(latest[sym])
                sell_val = pos["shares"] * sell_p * (1 - get_fee(sym))
                pnl = sell_val - (pos["shares"] * pos["entry_price"] * (1 + get_fee(sym)))
                state["cash"] += sell_val
                del state["slots"][sym]
                actions.append(f"ROTATION EXIT: Sold {pos['shares']} {sym} @ Rs.{sell_p:.2f} (PnL: Rs.{pnl:+.2f})")
                log_journal("V3_SELL_ROTATION", sym, pos["shares"], sell_p, float(ema50[sym]), pnl, state["cash"])

        tot_port = state["cash"] + sum(state["slots"][s]["shares"] * float(latest[s]) for s in state["slots"])
        weights = [W1, W2]
        for idx, sym in enumerate(top2):
            if sym not in state["slots"] and pd.notna(latest[sym]):
                alloc = min(state["cash"], tot_port * weights[idx])
                buy_p = float(latest[sym])
                qty = int(alloc // (buy_p * (1 + get_fee(sym))))
                if qty > 0:
                    state["cash"] -= qty * buy_p * (1 + get_fee(sym))
                    state["slots"][sym] = {"shares": qty, "entry_price": buy_p, "weight": weights[idx]}
                    actions.append(f"BUY ({int(weights[idx]*100)}% Slot): {qty} {sym} @ Rs.{buy_p:.2f}")
                    log_journal("V3_BUY", sym, qty, buy_p, float(ema50[sym]), 0.0, tot_port)

        state["last_rebalance"] = today_date.isoformat()

    # 3. Park remaining idle cash into LIQUIDBEES.NS
    if pd.notna(latest[SAFE_HAVEN]) and state["cash"] > (float(latest[SAFE_HAVEN]) * 1.01):
        liq_p = float(latest[SAFE_HAVEN])
        l_qty = int(state["cash"] // (liq_p * (1 + get_fee(SAFE_HAVEN))))
        if l_qty > 0:
            state["cash"] -= l_qty * liq_p * (1 + get_fee(SAFE_HAVEN))
            if state["liquid_shares"] > 0:
                tot_cost = (state["liquid_shares"] * state["liquid_entry"]) + (l_qty * liq_p)
                state["liquid_shares"] += l_qty
                state["liquid_entry"] = tot_cost / state["liquid_shares"]
            else:
                state["liquid_shares"] = l_qty
                state["liquid_entry"] = liq_p
            actions.append(f"SAFE HAVEN: Parked {l_qty} {SAFE_HAVEN} @ Rs.{liq_p:.2f}")
            log_journal("V3_BUY_LIQUID", SAFE_HAVEN, l_qty, liq_p, 0.0, 0.0, state["cash"])

    save_state(state)
    sync_shared_state(state)

    pos_lines = []
    tot_pos_val = 0.0
    for sym, pos in state["slots"].items():
        live_p = float(latest[sym])
        floor_p = float(ema50[sym])
        val = pos["shares"] * live_p
        tot_pos_val += val
        pos_lines.append(
            f"- {sym} ({int(pos['weight']*100)}%): {pos['shares']} units | Entry Rs.{pos['entry_price']:.2f} -> Live Rs.{live_p:.2f} | 50-EMA Floor: Rs.{floor_p:.2f}"
        )

    if state["liquid_shares"] > 0:
        liq_live = float(latest[SAFE_HAVEN])
        liq_val = state["liquid_shares"] * liq_live
        tot_pos_val += liq_val
        pos_lines.append(f"- {SAFE_HAVEN} (Cash Yield): {state['liquid_shares']} units @ Rs.{liq_live:.2f}")

    tot_eq = state["cash"] + tot_pos_val
    pnl_pct = ((tot_eq - INITIAL_CAP) / INITIAL_CAP) * 100
    action_summary = "\n".join(actions) if actions else "No new trades today (Holding Top-2 60/40 steady)."

    if not actions:
        log_journal("V3_HOLD_SNAPSHOT", ",".join(state["slots"].keys()) or SAFE_HAVEN, 0, 0.0, 0.0, 0.0, tot_eq)

    report = (
        f"BOT 1: V3 60/40 CORE ({now_str})\n"
        f"----------------------------------------\n"
        f"{action_summary}\n\n"
        f"Active Holdings:\n" + ("\n".join(pos_lines) if pos_lines else "100% Cash") + "\n\n"
        f"Uninvested Cash: Rs.{state['cash']:.2f}\n"
        f"Total Equity: Rs.{tot_eq:.2f} ({pnl_pct:+.2f}%)"
    )
    print(report)
    send_telegram(report)


if __name__ == "__main__":
    run_v3_bot()
