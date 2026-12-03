"""Check USD/THB rate and send Telegram alerts when targets are hit.

Usage:
  python check_rate.py          # normal check (alerts only when a target is hit)
  python check_rate.py --test   # send current rate to Telegram as a test
"""

import json
import os
import sys
import tomllib
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).parent
CONFIG_FILE = ROOT / "config.toml"
STATE_FILE = ROOT / "state.json"
BKK = timezone(timedelta(hours=7))
UA = {"User-Agent": "Mozilla/5.0 (compatible; thb-usd-alert/1.0)"}


def http_json(url: str) -> dict:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


def get_mid_rate() -> tuple[float, str]:
    """Return (THB per 1 USD mid-market rate, source label)."""
    try:
        d = http_json("https://query1.finance.yahoo.com/v8/finance/chart/THB=X?interval=1m&range=1d")
        price = float(d["chart"]["result"][0]["meta"]["regularMarketPrice"])
        if 20 < price < 50:
            return price, "Yahoo Finance (เกือบเรียลไทม์)"
    except Exception as e:  # noqa: BLE001
        print(f"Yahoo failed: {e}", file=sys.stderr)
    d = http_json("https://open.er-api.com/v6/latest/USD")
    return float(d["rates"]["THB"]), "open.er-api.com (อัปเดตวันละครั้ง)"


def send_telegram(text: str) -> None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        print("[no Telegram secrets] would send:\n" + text)
        return
    data = urllib.parse.urlencode({"chat_id": chat_id, "text": text}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=data)
    with urllib.request.urlopen(req, timeout=20) as r:
        r.read()


def alert_key(a: dict) -> str:
    return f"{a['when']}:{float(a['target']):.4f}"


def main() -> None:
    cfg = tomllib.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    spread = float(cfg.get("dime_spread", 0.0))
    gap = float(cfg.get("rearm_gap", 0.05))
    alerts = [a for a in cfg.get("alert", []) if a.get("enabled", True)]

    mid, source = get_mid_rate()
    dime = mid + spread
    now = datetime.now(BKK).strftime("%d/%m/%Y %H:%M")
    print(f"{now} mid={mid:.4f} dime≈{dime:.4f} source={source}")

    if "--test" in sys.argv:
        send_telegram(
            f"✅ ทดสอบระบบเตือนค่าเงิน\n"
            f"เรต Dime โดยประมาณ: {dime:.2f} บาท/USD\n"
            f"เรตกลางตลาด: {mid:.4f} (ส่วนต่างที่ตั้งไว้ {spread:+.2f})\n"
            f"ค่าที่เฝ้าอยู่: " + (", ".join(f"{'≤' if a['when']=='below' else '≥'}{a['target']}" for a in alerts) or "-")
            + f"\nเวลา {now} น. | แหล่ง: {source}"
        )
        return

    state = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
    fired: dict = state.get("fired", {})
    active_keys = {alert_key(a) for a in alerts}
    fired = {k: v for k, v in fired.items() if k in active_keys}  # drop removed alerts

    for a in alerts:
        target = float(a["target"])
        below = a["when"] == "below"
        key = alert_key(a)
        hit = dime <= target if below else dime >= target
        rearmed = dime > target + gap if below else dime < target - gap

        if hit and key not in fired:
            arrow = "📉 ต่ำกว่า" if below else "📈 สูงกว่า"
            send_telegram(
                f"🔔 USD/THB ถึงเป้าแล้ว!\n"
                f"เรต Dime โดยประมาณ: {dime:.2f} บาท/USD ({arrow}หรือเท่ากับ {target:.2f})\n"
                f"เรตกลางตลาด: {mid:.4f}\n"
                + (f"📝 {a['note']}\n" if a.get("note") else "")
                + f"เวลา {now} น. | แหล่ง: {source}\n"
                f"⚠️ เรตจริงในแอปอาจต่างเล็กน้อย เช็กในแอปก่อนแลก"
            )
            fired[key] = now
        elif rearmed and key in fired:
            del fired[key]  # rate moved away; ready to alert again next time

    new_state = {"fired": fired}
    if new_state != {"fired": state.get("fired", {})}:
        STATE_FILE.write_text(json.dumps(new_state, ensure_ascii=False, indent=2) + "\n")
        print("state changed")


if __name__ == "__main__":
    main()
