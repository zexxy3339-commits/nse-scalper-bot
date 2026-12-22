import json
import os
from pathlib import Path
import requests
import yfinance as yf

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
ALLOWED_CHAT_ID = str(os.getenv("TELEGRAM_CHAT_ID", "6594630019"))
STATE_FILE = Path("portfolio_state.json")

DEFAULT_BOTS = {
    "BOT 1 | paper_trader": {"cash": 10000.0, "holdings": {}},
    "BOT 2 | v3_portfolio": {"cash": 6000.0, "holdings": {}},
    "BOT 3 | quant_ensemble": {"cash": 5000.0, "holdings": {}},
    "BOT 4 | scalper": {"cash": 25000.0, "holdings": {}},
}

def load_state() -> dict:
    state = {"last_update_id": 0, "bots": {}}
    if STATE_FILE.exists():
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    bots = state.setdefault("bots", {})
    for name, default_info in DEFAULT_BOTS.items():
        bots.setdefault(name, json.loads(json.dumps(default_info)))
    return state

def save_state(state: dict) -> None:
    STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")

def fetch_ltp(symbol: str) -> float | None:
    try:
        df = yf.download(symbol, period="2d", interval="5m", progress=False)
        if df.empty:
            return None
        close_col = df["Close"]
        if hasattr(close_col, "columns"):
            close_col = close_col.iloc[:, 0]
        return float(close_col.dropna().iloc[-1])
    except Exception:
        return None

def build_portfolio_report(state: dict) -> str:
    lines = ["LIVE PAPER PORTFOLIO (ALL 4 BOTS)", ""]
    grand_total = 0.0
    price_cache: dict[str, float | None] = {}

    for bot_name in sorted(state.get("bots", {}).keys()):
        info = state["bots"][bot_name]
        cash = float(info.get("cash", 0.0))
        holdings = info.get("holdings", {})
        holdings_val = 0.0
        pos_lines = []

        for sym, pos in holdings.items():
            qty = float(pos.get("qty", 0))
            avg = float(pos.get("avg", 0.0))
            if qty == 0:
                continue
            if sym not in price_cache:
                price_cache[sym] = fetch_ltp(sym)
            ltp = price_cache[sym] if price_cache[sym] is not None else avg
            pnl = (ltp - avg) * qty
            if qty > 0:
                holdings_val += qty * ltp
                pos_lines.append(f"  - LONG {sym}: {qty:g} @ Rs.{ltp:.2f} (P&L: Rs.{pnl:+.2f})")
            else:
                holdings_val += pnl
                pos_lines.append(f"  - SHORT {sym}: {abs(qty):g} @ Rs.{ltp:.2f} (P&L: Rs.{pnl:+.2f})")

        bot_total = cash + holdings_val
        grand_total += bot_total
        lines.append(f"{bot_name}: Rs.{bot_total:,.2f} (Cash: Rs.{cash:,.2f})")
        lines.extend(pos_lines if pos_lines else ["  - No open positions"])

    lines.append("")
    lines.append(f"Combined Value: Rs.{grand_total:,.2f}")
    return "\n".join(lines)

def send_reply(chat_id: str, text: str) -> None:
    url = "https://" + "api.telegram.org" + f"/bot{BOT_TOKEN}/sendMessage"
    resp = requests.post(
        url,
        json={"chat_id": chat_id, "text": text, "disable_web_page_preview": True},
        timeout=10,
    )
    print("sendMessage status:", resp.status_code, resp.text[:200])

def main() -> None:
    if not BOT_TOKEN:
        print("ERROR: TELEGRAM_BOT_TOKEN secret is empty.")
        return

    state = load_state()
    offset = int(state.get("last_update_id", 0)) + 1
    url = "https://" + "api.telegram.org" + f"/bot{BOT_TOKEN}/getUpdates"
    resp = requests.get(url, params={"offset": offset, "timeout": 5}, timeout=15)
    data = resp.json()
    results = data.get("result", [])
    print("getUpdates status:", resp.status_code, "ok:", data.get("ok"), "count:", len(results))
    if not data.get("ok"):
        print("Telegram error:", data)
        return

    should_reply = False
    for upd in results:
        upd_id = int(upd["update_id"])
        state["last_update_id"] = max(int(state.get("last_update_id", 0)), upd_id)

        msg = upd.get("message") or {}
        chat_id = str((msg.get("chat") or {}).get("id", ""))
        text = (msg.get("text") or "").strip().lower()
        print("Seen message:", chat_id, repr(text))

        if chat_id == ALLOWED_CHAT_ID and (
            text.startswith("/start") or text.startswith("/portfolio")
        ):
            should_reply = True

    if should_reply:
        send_reply(ALLOWED_CHAT_ID, build_portfolio_report(state))
        print("Sent portfolio reply.")
    else:
        print("No matching /start or /portfolio message found.")

    save_state(state)

if __name__ == "__main__":
    main()
