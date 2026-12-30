#!/usr/bin/env python3
"""Kortopi Perps Steady — runner live predicted.gg, satu tick per panggilan.

Strategi konservatif MPPM gamma=10 untuk predicted-perps-week-01. Skor
MPPM gamma tinggi berperilaku kira-kira mu - 5*sigma^2, jadi varians
dihukum jauh lebih keras daripada return mentah. Enam perp likuid dengan
arah seimbang long/short menekan beta kripto bersama, gross hanya 48%
equity menjauhkan risiko likuidasi (skor lantai -100), dan flatten
terjadwal sebelum akhir split mengunci hasil split.

Kredensial hanya dari env PREDICTED_API_KEY, commit8 dari env COMMIT8.
Transport curl subprocess timeout 20 detik. DRY_RUN=1 memakai mock.
Accepted bukan filled: heartbeat mencatat hasil kirim apa adanya.
"""
import fcntl
import json
import math
import os
import subprocess
import sys
from datetime import datetime, timezone, timedelta
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP

BASE = os.environ.get("PREDICTED_BASE", "https://api.predicted.gg")
HANDLE = os.environ.get("PREDICTED_HANDLE", "kortopi-perps-steady")
STATE_DIR = os.environ.get(
    "BOT_STATE_DIR",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "state"))
DRY_RUN = os.environ.get("DRY_RUN") == "1"

# Batas risiko sebagai fraksi equity, ditetapkan sebelum bot jalan.
GROSS_CAP = 0.48
SYMBOL_WEIGHT = 0.08
ORDER_CAP = 0.24
REBALANCE_BAND = 0.015
LOSS_BRAKE = -0.0035
HALF_LOCK_GAIN = 0.0030
TRANCHES = 2

# Arah seimbang: long tiga perp terlikuid, short tiga altcoin beta tinggi.
TARGET_SIGN = {
    "BTC-PERP.HYPERLIQUID": 1,
    "ETH-PERP.HYPERLIQUID": 1,
    "SOL-PERP.HYPERLIQUID": 1,
    "HYPE-PERP.HYPERLIQUID": -1,
    "XRP-PERP.HYPERLIQUID": -1,
    "DOGE-PERP.HYPERLIQUID": -1,
}

# Split hari kalender UTC; split terakhir parsial berakhir di deadline.
SPLIT_ENDS = [
    datetime(2026, 12, 31, tzinfo=timezone.utc),
    datetime(2027, 1, 1, tzinfo=timezone.utc),
    datetime(2027, 1, 2, tzinfo=timezone.utc),
    datetime(2027, 1, 2, 23, 48, tzinfo=timezone.utc),
]
FLATTEN_LEAD = timedelta(minutes=30)


def now_utc():
    override = os.environ.get("BOT_NOW")
    if override:
        return datetime.fromisoformat(override.replace("Z", "+00:00"))
    return datetime.now(timezone.utc)


def split_key(now):
    for end in SPLIT_ENDS:
        if now < end:
            return end.date().isoformat()
    return "final"


def in_flatten_window(now):
    return any(end - FLATTEN_LEAD <= now < end for end in SPLIT_ENDS) \
        or now >= SPLIT_ENDS[-1]


def round_down_step(value, step):
    if not step or float(step) <= 0:
        return float(value)
    units = Decimal(str(value)) / Decimal(str(step))
    return float(units.to_integral_value(rounding=ROUND_DOWN)
                 * Decimal(str(step)))


def round_price(value, tick):
    if not tick or float(tick) <= 0:
        return float(value)
    units = Decimal(str(value)) / Decimal(str(tick))
    return float(units.to_integral_value(rounding=ROUND_HALF_UP)
                 * Decimal(str(tick)))


def fnum(value, default=0.0):
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result if math.isfinite(result) else default


class CurlTransport:
    """HTTP lewat curl; API key tidak pernah ditulis ke log."""

    def __init__(self, api_key, timeout=20):
        self.api_key = api_key
        self.timeout = timeout

    def request(self, method, path, body=None):
        cmd = ["curl", "-sS", "-m", str(self.timeout), "-X", method,
               "-H", "Authorization: Bearer " + self.api_key,
               "-H", "Content-Type: application/json",
               "-H", "User-Agent: " + HANDLE,
               "-w", "\n%{http_code}", BASE + path]
        if body is not None:
            cmd += ["-d", json.dumps(body)]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        text, _, code = proc.stdout.rpartition("\n")
        try:
            status = int(code)
        except ValueError:
            status = 0
        try:
            payload = json.loads(text) if text else {}
        except ValueError:
            payload = {"raw": text[:500]}
        return status, payload


class MockTransport:
    """Transport kering untuk tes dan DRY_RUN; tidak menyentuh jaringan."""

    def __init__(self, equity=100000.0):
        self.equity = equity
        self.positions = {}
        self.orders = []

    def request(self, method, path, body=None):
        if method == "GET" and path.startswith("/v1/account"):
            return 200, {"equity": str(self.equity),
                         "cash": str(self.equity)}
        if method == "GET" and path.startswith("/v1/positions"):
            return 200, {"items": [
                {"symbol": symbol, "asset_class": "crypto",
                 "qty": "1" if fnum(p.get("market_value")) >= 0 else "-1",
                 # Venue: market_value bertanda, short negatif.
                 "market_value": str(fnum(p.get("market_value")))}
                for symbol, p in self.positions.items()
                if fnum(p.get("market_value"))]}
        if method == "GET":
            return 404, {"code": "not_found"}
        self.orders.append(body)
        sign = 1 if body["side"] == "buy" else -1
        symbol = body["symbol"]
        current = fnum(self.positions.get(symbol, {}).get("market_value"))
        self.positions[symbol] = {
            "qty": "1", "market_value": str(current + sign * fnum(body.get("notional")))}
        return 202, {"order": {"client_order_id": body["client_order_id"],
                                "status": "filled"}}


class State:
    def __init__(self, path):
        self.path = path
        self.data = {"counter": 0, "sent": [], "blocked": {},
                     "half_lock": {}, "halted": {}, "split_start_equity": {}}
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                self.data.update(json.load(f))

    def save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)

    def next_id(self, commit8):
        self.data["counter"] += 1
        client_id = "mf1.%s.%d" % (commit8, self.data["counter"])
        self.data["sent"].append(client_id)
        self.save()  # counter persisten SEBELUM order dikirim
        return client_id


class Bot:
    def __init__(self, transport, commit8, state):
        self.t = transport
        self.commit8 = commit8
        self.state = state

    def _positions(self, pos_resp):
        raw = pos_resp.get("items", pos_resp.get("positions", [])) \
            if isinstance(pos_resp, dict) else []
        if isinstance(raw, dict):
            raw = [{"symbol": s, **p} for s, p in raw.items()]
        # market_value venue SUDAH bertanda (short negatif, terverifikasi
        # live 2026-12-30: HYPE qty -2519 market_value -164373).
        # Mengalikannya lagi dengan tanda qty membalik short jadi long
        # semu, bot menjual tiap tick sampai short membengkak ~160rb
        # per simbol dan sell berikutnya ditolak 422 order_refused
        # karena buying power margin habis. Baca apa adanya.
        return {p["symbol"]: fnum(p.get("market_value"))
                for p in raw if isinstance(p, dict) and p.get("symbol")}

    def _place(self, symbol, side, notional, results):
        client_id = self.state.next_id(self.commit8)
        # Venue mencatat perp Hyperliquid sebagai asset_class "crypto"
        # dengan time_in_force "gtc" (order terisi mf1.511c5cba.*);
        # "perp"/"day" ditolak HTTP 400.
        body = {"symbol": symbol, "asset_class": "crypto", "side": side,
                "type": "market", "time_in_force": "gtc",
                "extended_hours": False, "notional": repr(round(notional, 2)),
                "client_order_id": client_id}
        status, payload = self.t.request("POST", "/v1/orders", body)
        blob = json.dumps(payload).lower()
        error = None
        for code in ("session_closed", "insufficient_buying_power",
                     "volume_cap", "below_min_qty", "qty_increment",
                     "price_increment"):
            if code in blob:
                error = code
                break
        if error is None and status >= 400:
            error = str(payload.get("code") or payload.get("error")
                        or payload.get("message") or status)[:200]
        results.append({"client_order_id": client_id, "symbol": symbol,
                        "side": side, "notional": body["notional"],
                        "http": status, "error": error,
                        # Detail penolakan venue apa adanya (tanpa secret)
                        # agar sebab 4xx tidak tersembunyi di heartbeat.
                        "resp_message": str(payload.get("message")
                                            or payload.get("detail")
                                            or "")[:300] if status >= 400 else "",
                        "status": (payload.get("order") or {}).get("status")})
        return error

    def tick(self, now=None):
        now = now or now_utc()
        key = split_key(now)
        status, account = self.t.request("GET", "/v1/account")
        account = account if isinstance(account, dict) else {}
        equity = fnum(account.get("equity") or account.get("cash"))
        pos_status, pos_resp = (self.t.request("GET", "/v1/positions")
                                if status == 200 else (0, {}))
        positions = self._positions(pos_resp)
        results = []
        note = None
        if status != 200 or pos_status != 200 or equity <= 0:
            note = "portfolio_unreadable"
        else:
            start = self.state.data["split_start_equity"].setdefault(key, equity)
            self.state.save()
            split_pnl = (equity - start) / start if start else 0.0
            flatten = in_flatten_window(now)
            if split_pnl <= LOSS_BRAKE:
                flatten = True
                self.state.data["halted"][key] = True
                self.state.save()
                note = "loss_brake"
            halted = bool(self.state.data["halted"].get(key))
            scale = 1.0
            if split_pnl >= HALF_LOCK_GAIN and not self.state.data["half_lock"].get(key):
                self.state.data["half_lock"][key] = True
                self.state.save()
                note = "half_lock"
            if self.state.data["half_lock"].get(key):
                scale = 0.5
            blocked = self.state.data["blocked"].setdefault(key, [])
            # Guard exposure keras: gross di atas cap hanya boleh
            # dikurangi menuju nol (buy menutup short berlebih),
            # tidak ada entry/rebalance yang menaikkan gross.
            gross_now = sum(abs(v) for v in positions.values())
            reducing = gross_now > GROSS_CAP * equity
            if reducing and not flatten:
                note = note or "exposure_guard_reduce"
            for symbol, sign in TARGET_SIGN.items():
                current = positions.get(symbol, 0.0)
                if flatten or halted or reducing:
                    target = 0.0
                else:
                    target = sign * SYMBOL_WEIGHT * equity * scale / TRANCHES \
                        + (current if abs(current) > SYMBOL_WEIGHT * equity * scale / TRANCHES else 0.0)
                    cap = sign * SYMBOL_WEIGHT * equity * scale
                    target = min(target, cap) if sign > 0 else max(target, cap)
                delta = target - current
                if abs(delta) < REBALANCE_BAND * equity and not (flatten and current):
                    continue
                if flatten and abs(current) < 1.0:
                    continue  # dust
                side = "buy" if delta > 0 else "sell"
                if side == "buy" and symbol in blocked and not flatten:
                    continue
                notional = min(abs(delta), ORDER_CAP * equity)
                error = self._place(symbol, side, notional, results)
                if error in ("session_closed", "insufficient_buying_power"):
                    note = error
                    break
                if error == "volume_cap" and side == "buy":
                    blocked.append(symbol)
                    self.state.save()
            gross = sum(abs(v) for v in positions.values())
            if gross > GROSS_CAP * equity and not flatten:
                note = note or "gross_cap_exceeded"
        heartbeat = {"ts": now.isoformat(), "split": key, "equity": equity,
                     "positions": positions, "orders": results, "note": note}
        return heartbeat


def main():
    os.makedirs(STATE_DIR, exist_ok=True)
    lock = open(os.path.join(STATE_DIR, "tick.lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print(json.dumps({"note": "tick_already_running"}))
        return
    state = State(os.path.join(STATE_DIR, "state.json"))
    if DRY_RUN:
        transport = MockTransport()
    else:
        transport = CurlTransport(os.environ["PREDICTED_API_KEY"])
    bot = Bot(transport, os.environ.get("COMMIT8", "00000000"), state)
    heartbeat = bot.tick()
    tmp = os.path.join(STATE_DIR, "heartbeat.json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(heartbeat, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, os.path.join(STATE_DIR, "heartbeat.json"))
    print(json.dumps(heartbeat))


if __name__ == "__main__":
    main()
