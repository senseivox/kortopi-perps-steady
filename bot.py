#!/usr/bin/env python3
"""Kortopi Perps Steady — runner live predicted.gg (satu tick per panggilan).

Strategi konservatif untuk MPPM gamma=10 pada sisa split predicted-perps-week-01.
Tidak ada kredensial di kode: API key hanya dari env PREDICTED_API_KEY,
commit8 dari env COMMIT8. Transport memakai curl subprocess dengan timeout.
Mode DRY_RUN=1 memakai transport mock dan tidak menyentuh jaringan order.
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
STATE_DIR = os.environ.get("BOT_STATE_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "state"))
DRY_RUN = os.environ.get("DRY_RUN") == "1"

# --- Batas risiko (fraksi equity) ---
GROSS_CAP = 0.48          # total notional maks 48% equity (leverage gross 0,48x)
SYMBOL_WEIGHT = 0.08      # target per perp 8% equity (6 perp)
ORDER_CAP = 0.24          # satu order maks 24% equity
REBALANCE_BAND = 0.015    # order hanya bila deviasi > 1,5% equity
DAILY_LOSS_BRAKE = -0.0035  # PnL split <= -0,35% equity -> flatten + halt split itu
HALF_LOCK_GAIN = 0.0030   # PnL split >= +0,30% -> kurangi gross separuh, sekali/split
TRANCHES = 2              # entry bertahap 2 tranche per split

SYMBOLS = [
    "BTC-PERP.HYPERLIQUID", "ETH-PERP.HYPERLIQUID", "SOL-PERP.HYPERLIQUID",
    "HYPE-PERP.HYPERLIQUID", "XRP-PERP.HYPERLIQUID", "DOGE-PERP.HYPERLIQUID",
]
# Arah fallback seimbang long/short agar beta kripto tidak mendominasi:
# long tiga perp paling likuid, short tiga altcoin yang lebih beta.
FALLBACK_SIGN = {
    "BTC-PERP.HYPERLIQUID": 1, "ETH-PERP.HYPERLIQUID": 1,
    "SOL-PERP.HYPERLIQUID": 1, "HYPE-PERP.HYPERLIQUID": -1,
    "XRP-PERP.HYPERLIQUID": -1, "DOGE-PERP.HYPERLIQUID": -1,
}

# Split = hari kalender UTC; split terakhir parsial berakhir di deadline.
SPLIT_ENDS_UTC = [
    datetime(2026, 12, 31, 0, 0, tzinfo=timezone.utc),
    datetime(2027, 1, 1, 0, 0, tzinfo=timezone.utc),
    datetime(2027, 1, 2, 0, 0, tzinfo=timezone.utc),
    datetime(2027, 1, 2, 23, 48, tzinfo=timezone.utc),
]
FLATTEN_LEAD = timedelta(minutes=30)


def now_utc():
    override = os.environ.get("BOT_NOW")
    if override:
        return datetime.fromisoformat(override.replace("Z", "+00:00"))
    return datetime.now(timezone.utc)


def split_key(now):
    """Kunci split berjalan: akhir split terdekat di masa depan, atau 'final'."""
    for end in SPLIT_ENDS_UTC:
        if now < end:
            return end.isoformat()
    return "final"


def in_flatten_window(now):
    return any(end - FLATTEN_LEAD <= now < end for end in SPLIT_ENDS_UTC) \
        or now >= SPLIT_ENDS_UTC[-1]


def round_down_step(value, step):
    if not step or float(step) <= 0:
        return float(value)
    d = Decimal(str(value)) / Decimal(str(step))
    return float(d.to_integral_value(rounding=ROUND_DOWN) * Decimal(str(step)))


def round_price(value, tick):
    if not tick or float(tick) <= 0:
        return float(value)
    d = Decimal(str(value)) / Decimal(str(tick))
    return float(d.to_integral_value(rounding=ROUND_HALF_UP) * Decimal(str(tick)))


class CurlTransport:
    """Transport HTTP via curl subprocess, timeout jelas, key tidak pernah dilog."""

    def __init__(self, api_key, timeout=20):
        self.api_key = api_key
        self.timeout = timeout

    def request(self, method, path, body=None):
        cmd = ["curl", "-sS", "-m", str(self.timeout), "-X", method,
               "-H", "Authorization: Bearer " + self.api_key,
               "-H", "Content-Type: application/json",
               "-w", "\n%{http_code}", BASE + path]
        if body is not None:
            cmd += ["-d", json.dumps(body)]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True,
                                  timeout=self.timeout + 5)
        except subprocess.TimeoutExpired:
            # Timeout subprocess adalah kegagalan transport biasa, bukan
            # alasan tick crash tanpa heartbeat.
            return 0, {"code": "transport_error", "message": "curl timeout"}
        out = proc.stdout
        if "\n" not in out:
            return 0, {"code": "transport_error", "message": proc.stderr.strip()[:200]}
        text, _, code = out.rpartition("\n")
        try:
            return int(code), json.loads(text) if text else {}
        except (ValueError, json.JSONDecodeError):
            return int(code) if code.isdigit() else 0, {"code": "bad_json", "message": text[:200]}


class MockTransport:
    """Transport dry-run: akun datar, order diterima, tanpa jaringan."""

    def __init__(self):
        self.orders = []
        self.positions = {}

    def request(self, method, path, body=None):
        if path.startswith("/v1/account"):
            return 200, {"equity": "100000", "cash": "100000"}
        if path.startswith("/v1/instruments"):
            return 200, {"items": [
                {"symbol": s, "asset_class": "crypto", "instrument_type": "perp",
                 "min_qty": "0.01", "qty_increment": "0.01",
                 "price_increment": "0.0001", "tradable": True,
                 "close_only": False} for s in SYMBOLS]}
        if path.startswith("/v1/positions"):
            return 200, {"items": [
                {"symbol": s, "asset_class": "crypto", "instrument_type": "perp",
                 "qty": str(q), "avg_cost": "1", "mark_price": "1",
                 "market_value": str(abs(q))}
                for s, q in self.positions.items() if q]}
        if path.startswith("/v1/orders") and method == "GET":
            return 200, {"items": self.orders}
        if path.startswith("/v1/orders") and method == "POST":
            self.orders.append(body)
            return 201, {"order": {"id": f"mock-{len(self.orders)}",
                                   "status": "filled",
                                   "client_order_id": body["client_order_id"]}}
        return 404, {"code": "not_found"}


class State:
    def __init__(self, path):
        self.path = path
        self.data = {"counter": 0, "sent_client_ids": [], "blocked_buy": {},
                     "half_lock_split": None, "halt_split": None,
                     "tranche_split": {}, "split_start_equity": {}}
        if os.path.exists(path):
            with open(path) as f:
                self.data.update(json.load(f))

    def save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.data, f)
            f.flush()
            # fsync sebelum replace: counter client_order_id yang sudah
            # "disimpan sebelum kirim" harus benar-benar tahan crash/power
            # loss, bukan hanya ada di page cache.
            os.fsync(f.fileno())
        os.replace(tmp, self.path)


def fnum(v, default=0.0):
    try:
        out = float(v)
    except (TypeError, ValueError):
        return default
    # NaN/inf dari payload rusak tidak boleh merambat ke sizing order.
    return out if math.isfinite(out) else default


class Bot:
    def __init__(self, transport, commit8, state):
        self.t = transport
        self.commit8 = commit8
        self.state = state
        self.results = []

    def next_client_id(self):
        self.state.data["counter"] += 1
        cid = f"mf1.{self.commit8}.{self.state.data['counter']}"
        self.state.data["sent_client_ids"].append(cid)
        self.state.save()  # simpan sebelum kirim: anti duplikat saat crash
        return cid

    def place(self, symbol, side, notional=None, qty=None, price=None, inst=None,
              exact_qty=False):
        body = {"symbol": symbol, "asset_class": "crypto", "side": side,
                "type": "market", "time_in_force": "gtc", "extended_hours": False,
                "client_order_id": self.next_client_id()}
        if qty is not None:
            # Flatten memakai qty exact posisi agar rounding tidak menyisakan
            # dust yang tidak bisa ditutup; order parsial dibulatkan ke bawah.
            q = abs(qty) if exact_qty else round_down_step(
                abs(qty), (inst or {}).get("qty_increment"))
            body["qty"] = repr(q)
        if notional is not None:
            body["notional"] = repr(round(abs(notional), 2))
        if price is not None:
            body["type"] = "limit"
            body["limit_price"] = repr(round_price(price, (inst or {}).get("price_increment")))
        status, resp = self.t.request("POST", "/v1/orders", body)
        order = resp.get("order") if isinstance(resp, dict) else None
        self.results.append({"symbol": symbol, "side": side, "http": status,
                             "client_order_id": body["client_order_id"],
                             "resp_code": resp.get("code") if isinstance(resp, dict) else None,
                             "resp_status": (order or {}).get("status") if isinstance(order, dict) else None})
        return status, resp

    def handle_error(self, symbol, side, resp, today):
        code = str((resp or {}).get("code") or (resp or {}).get("message") or "").lower()
        if "session_closed" in code:
            return "session_closed"
        if "volume_cap" in code or "max_qty" in code:
            if side == "buy":
                self.state.data["blocked_buy"][symbol] = today
                self.state.save()
            return "volume_cap"
        if "below_min_qty" in code:
            return "below_min_qty"
        if "insufficient" in code or "buying_power" in code:
            return "insufficient_buying_power"
        return code or "unknown"

    def tick(self, now=None):
        now = now or now_utc()
        today = split_key(now)
        heartbeat = {"ts": now.isoformat(), "split": today, "dry_run": DRY_RUN,
                     "equity": None, "positions": {}, "split_pnl": None, "orders": []}

        status, account = self.t.request("GET", "/v1/account")
        if status != 200:
            heartbeat["note"] = f"account_http_{status}"
            return heartbeat
        equity = fnum(account.get("equity") or account.get("cash"), 100000.0)
        if equity <= 0:
            # Equity nol/negatif berarti payload akun tidak bisa dipercaya
            # untuk sizing; jangan order dan jangan anchor PnL split.
            heartbeat["note"] = "invalid_equity"
            return heartbeat
        # PnL split diukur dari equity tick pertama split ini (akun tidak
        # menyediakan day_pnl); anchor disimpan agar brake/half-lock stabil.
        anchors = self.state.data.setdefault("split_start_equity", {})
        if today not in anchors:
            anchors[today] = equity
            self.state.save()
        split_pnl = equity - anchors[today]
        heartbeat.update(equity=equity, split_pnl=split_pnl)

        _, inst_resp = self.t.request(
            "GET", "/v1/instruments?asset_class=crypto&instrument_type=perp&limit=100")
        instruments = {i["symbol"]: i for i in inst_resp.get("items", [])
                       if i.get("symbol") in SYMBOLS
                       and i.get("instrument_type") == "perp"}
        _, pos_resp = self.t.request("GET", "/v1/positions")
        positions = {}
        for p in pos_resp.get("items", pos_resp.get("positions", [])):
            if p.get("symbol") in SYMBOLS:
                positions[p["symbol"]] = fnum(p.get("market_value")) * (1 if fnum(p.get("qty")) >= 0 else -1)
                heartbeat["positions"][p["symbol"]] = {"qty": p.get("qty"),
                                                       "market_value": p.get("market_value")}

        flatten = in_flatten_window(now) or split_pnl <= DAILY_LOSS_BRAKE * equity \
            or self.state.data.get("halt_split") == today
        if split_pnl <= DAILY_LOSS_BRAKE * equity:
            self.state.data["halt_split"] = today
            self.state.save()

        if flatten:
            for symbol, value in list(positions.items()):
                if abs(value) < 1:
                    continue
                inst = instruments.get(symbol, {})
                qty = abs(fnum(next((p.get("qty") for p in pos_resp.get("items", [])
                                     if p.get("symbol") == symbol), 0)))
                side = "sell" if value > 0 else "buy"
                st, resp = self.place(symbol, side, qty=qty, inst=inst,
                                      exact_qty=True)
                if st >= 400:
                    err = self.handle_error(symbol, side, resp, today)
                    if err == "below_min_qty":
                        heartbeat.setdefault("dust", []).append(symbol)  # skip dust
            heartbeat["orders"] = self.results
            heartbeat["note"] = "flatten"
            return heartbeat

        # Half-lock sekali per split bila untung split melewati ambang.
        scale = 1.0
        if split_pnl >= HALF_LOCK_GAIN * equity:
            if self.state.data.get("half_lock_split") != today:
                self.state.data["half_lock_split"] = today
                self.state.save()
            scale = 0.5

        # Tranche entry: separuh target pada tranche pertama split ini.
        tranche = self.state.data["tranche_split"].get(today, 0)
        ramp = min(1.0, (tranche + 1) / TRANCHES)
        self.state.data["tranche_split"][today] = min(TRANCHES, tranche + 1)
        self.state.save()

        blocked = {s for s, d in self.state.data["blocked_buy"].items() if d == today}
        active = [s for s in SYMBOLS if s in instruments and s not in blocked]
        if not active:
            heartbeat["note"] = "no_active_symbols"
            heartbeat["orders"] = self.results
            return heartbeat
        weight = min(SYMBOL_WEIGHT, GROSS_CAP / len(active))

        for symbol in active:
            sign = FALLBACK_SIGN[symbol]
            target = sign * weight * equity * ramp * scale
            current = positions.get(symbol, 0.0)
            delta = target - current
            if abs(delta) <= REBALANCE_BAND * equity:
                continue
            delta = math.copysign(min(abs(delta), ORDER_CAP * equity), delta)
            side = "buy" if delta > 0 else "sell"
            if side == "buy" and symbol in blocked:
                continue
            st, resp = self.place(symbol, side, notional=abs(delta), inst=instruments[symbol])
            if st >= 400:
                err = self.handle_error(symbol, side, resp, today)
                if err in ("session_closed", "insufficient_buying_power"):
                    break  # jangan spam; tick berikutnya verifikasi dulu
        heartbeat["orders"] = self.results
        return heartbeat


def main():
    os.makedirs(STATE_DIR, exist_ok=True)
    lock_path = os.path.join(STATE_DIR, "tick.lock")
    lock_file = open(lock_path, "w")
    try:
        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print(json.dumps({"note": "tick_already_running"}))
        return 0
    commit8 = os.environ.get("COMMIT8", "00000000")
    if DRY_RUN:
        transport = MockTransport()
    else:
        api_key = os.environ.get("PREDICTED_API_KEY")
        if not api_key:
            print(json.dumps({"error": "PREDICTED_API_KEY belum diatur"}))
            return 2
        if commit8 == "00000000":
            print(json.dumps({"error": "COMMIT8 belum diatur"}))
            return 2
        transport = CurlTransport(api_key)
    state = State(os.path.join(STATE_DIR, "state.json"))
    heartbeat = Bot(transport, commit8, state).tick()
    hb_path = os.path.join(STATE_DIR, "heartbeat.json")
    tmp_path = hb_path + ".tmp"
    with open(tmp_path, "w") as f:
        json.dump(heartbeat, f, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_path, hb_path)
    print(json.dumps(heartbeat))
    return 0


if __name__ == "__main__":
    sys.exit(main())
