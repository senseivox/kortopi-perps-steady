import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import bot


def make_bot(transport=None):
    tmp = tempfile.mkdtemp()
    state = bot.State(os.path.join(tmp, "state.json"))
    return bot.Bot(transport or bot.MockTransport(), "abcd1234", state)


class TestRounding(unittest.TestCase):
    def test_qty_round_down(self):
        self.assertEqual(bot.round_down_step(1.234, 0.01), 1.23)

    def test_price_round_tick(self):
        self.assertAlmostEqual(bot.round_price(123.456, 0.01), 123.46)


class TestSchedule(unittest.TestCase):
    def test_flatten_window_split_end(self):
        self.assertTrue(bot.in_flatten_window(
            datetime(2026, 12, 30, 23, 35, tzinfo=timezone.utc)))
        self.assertFalse(bot.in_flatten_window(
            datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)))

    def test_flatten_window_deadline(self):
        self.assertTrue(bot.in_flatten_window(
            datetime(2027, 1, 2, 23, 30, tzinfo=timezone.utc)))
        self.assertTrue(bot.in_flatten_window(
            datetime(2027, 1, 3, 0, 0, tzinfo=timezone.utc)))

    def test_split_key(self):
        self.assertEqual(bot.split_key(
            datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)),
            "2026-12-31T00:00:00+00:00")
        self.assertEqual(bot.split_key(
            datetime(2027, 1, 2, 12, 0, tzinfo=timezone.utc)),
            "2027-01-02T23:48:00+00:00")


class TestTick(unittest.TestCase):
    def test_entry_orders_tagged_and_capped(self):
        b = make_bot()
        hb = b.tick(datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc))
        self.assertEqual(len(hb["orders"]), 6)
        for o in hb["orders"]:
            self.assertRegex(o["client_order_id"], r"^mf1\.abcd1234\.\d+$")
        notionals = [float(o["notional"]) for o in b.t.orders]
        self.assertTrue(all(n <= 0.24 * 100000 for n in notionals))
        # Tranche pertama = separuh gross cap 48%.
        self.assertLessEqual(sum(notionals), 0.24 * 100000 + 1)
        sides = {o["symbol"]: o["side"] for o in b.t.orders}
        self.assertEqual(sides["BTC-PERP.HYPERLIQUID"], "buy")
        self.assertEqual(sides["DOGE-PERP.HYPERLIQUID"], "sell")
        for o in b.t.orders:
            self.assertEqual(o["asset_class"], "crypto")
            self.assertEqual(o["time_in_force"], "gtc")

    def test_counter_unique_across_ticks(self):
        b = make_bot()
        b.tick(datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc))
        b.tick(datetime(2026, 12, 30, 13, 0, tzinfo=timezone.utc))
        ids = [o["client_order_id"] for o in b.t.orders]
        self.assertEqual(len(ids), len(set(ids)))

    def test_volume_cap_blocks_buy(self):
        class CapTransport(bot.MockTransport):
            def request(self, method, path, body=None):
                if method == "POST":
                    return 422, {"code": "volume_cap"}
                return super().request(method, path, body)
        b = make_bot(CapTransport())
        b.tick(datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc))
        self.assertTrue(b.state.data["blocked_buy"])

    def test_loss_brake_flattens(self):
        class LosingTransport(bot.MockTransport):
            def __init__(self):
                super().__init__()
                self.positions = {"BTC-PERP.HYPERLIQUID": 0.05}
                self.equity = "100000"

            def request(self, method, path, body=None):
                if path.startswith("/v1/account"):
                    return 200, {"equity": self.equity, "cash": self.equity}
                if path.startswith("/v1/positions"):
                    return 200, {"items": [
                        {"symbol": "BTC-PERP.HYPERLIQUID",
                         "asset_class": "crypto", "instrument_type": "perp",
                         "qty": "0.05", "market_value": "4000"}]}
                return super().request(method, path, body)
        t = LosingTransport()
        b = make_bot(t)
        b.tick(datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc))
        t.equity = "99500"  # -0,50% < brake -0,35%
        hb = b.tick(datetime(2026, 12, 30, 13, 0, tzinfo=timezone.utc))
        self.assertEqual(hb["note"], "flatten")
        self.assertEqual(b.t.orders[-1]["side"], "sell")
        self.assertEqual(b.t.orders[-1]["qty"], "0.05")


if __name__ == "__main__":
    unittest.main()
