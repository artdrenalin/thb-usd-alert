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


def send_telegram(text: str, silent: bool = False) -> None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        print(f"[no Telegram secrets] would send{' (silent)' if silent else ''}:\n" + text)
        return
    data = urllib.parse.urlencode({"chat_id": chat_id, "text": text, "disable_notification": "true" if silent else "false"}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=data)
    with urllib.request.urlopen(req, timeout=20) as r:
        r.read()


def latest_slot(times: list[str], now: datetime) -> datetime | None:
    """Most recent summary time (Bangkok) at or before now, looking back up to 1 day."""
    cands = []
    for day in (now.date(), now.date() - timedelta(days=1)):
        for t in times:
            h, m = map(int, t.split(":"))
            dt = datetime(day.year, day.month, day.day, h, m, tzinfo=BKK)
            if dt <= now:
                cands.append(dt)
    return max(cands) if cands else None


def alert_key(a: dict) -> str:
    return f"{a['when']}:{float(a['target']):.4f}"


def main() -> None:
    cfg = tomllib.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    spread = float(cfg.get("dime_spread", 0.0))
    gap = float(cfg.get("rearm_gap", 0.05))
    alerts = [a for a in cfg.get("alert", []) if a.get("enabled", True)]

    mid, source = get_mid_rate()
    dime = mid + spread
    now_dt = datetime.now(BKK)
    now = now_dt.strftime("%d/%m/%Y %H:%M")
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

    # --- silent rate summary: first run after each summary time ---
    summary = dict(state.get("summary", {}))
    slot = latest_slot(cfg.get("summary_times", []), now_dt)
    if slot:
        slot_id = slot.strftime("%Y-%m-%d %H:%M")
        if not summary.get("last_slot"):
            summary["last_slot"] = slot_id  # first run ever: start from the next slot
        elif summary["last_slot"] < slot_id:
            prev = summary.get("last_rate")
            change = f" ({dime - prev:+.2f} จากรอบก่อน)" if prev else ""
            lines = []
            for a in alerts:
                t = float(a["target"])
                dist = dime - t if a["when"] == "below" else t - dime
                sym = "≤" if a["when"] == "below" else "≥"
                lines.append(f"• เป้า {sym}{t:.2f}: " + ("✅ ถึงแล้ว" if dist <= 0 else f"ห่างอีก {dist:.2f} บาท"))
            send_telegram(
                f"📊 สรุปเรตรอบ {slot.strftime('%H:%M')} น.\n"
                f"เรต Dime โดยประมาณ: {dime:.2f} บาท/USD{change}\n"
                + ("\n".join(lines) + "\n" if lines else "")
                + f"เช็กเมื่อ {now} น.",
                silent=True,
            )
            summary = {"last_slot": slot_id, "last_rate": round(dime, 4)}

    new_state = {"fired": fired, "summary": summary}
    if new_state != state:
        STATE_FILE.write_text(json.dumps(new_state, ensure_ascii=False, indent=2) + "\n")
        print("state changed")


if __name__ == "__main__":
    main()
