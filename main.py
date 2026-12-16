"""Deterministic pump.fun paper-trading bot for make.fun replay v2.

Strategy: dip-recovery on liquid curves. A coin becomes a candidate only
after it has lived at least 100 slots, pulled back 12-45% from its peak
price, bounced at least 2% off the trough since that peak, and shows
recent buy flow (last 200 slots) at least matching sell flow, with at
least eight buys from at least five distinct buyers, totalling at
least 1 SOL and at least 10% of its real quote reserves. Real quote
reserves must be at least 10 SOL, so the 1%-of-real-reserves order cap
still allows a meaningful position. One buy per coin, never averaging
down, at most five open positions. Exits: +9% take-profit, -6%
stop-loss, or 800 slots maximum holding time, whichever comes first.
Orders fill two slots after the decision, so the flow and
liquidity gates exist to make sure the move survives the delay and the
per-side trading fees.

No randomness, no wall clock, no network, no file access: the same
event stream always yields the same orders.
"""

import json
import sys
from collections import deque

# --- strategy constants (lamports / slots / ratios) ---
MIN_AGE_SLOTS = 100
MAX_AGE_SLOTS = 200_000
DIP_MIN = 0.12
DIP_MAX = 0.45
RECOVERY_MIN = 0.02
PEAK_MAX_AGE = 6_000
MIN_REAL_LAMPORTS = 10_000_000_000
MIN_TRADES = 10
FLOW_WINDOW = 200
MIN_BUY_FLOW_LAMPORTS = 1_000_000_000
MIN_BUY_COUNT = 8
MIN_UNIQUE_BUYERS = 5
FLOW_RATIO = 1.0
MIN_BUY_FLOW_OF_REAL = 0.10
TARGET_SIZE_LAMPORTS = 250_000_000
MIN_SIZE_LAMPORTS = 11_000_000
TAKE_PROFIT = 0.09
STOP_LOSS = 0.06
MAX_HOLD_SLOTS = 800
SLIPPAGE_BPS = 5_000


class Coin:
    __slots__ = (
        "created_slot", "peak_price", "peak_slot", "trough_price",
        "price", "real_quote", "trades", "flow", "buy_flow",
        "sell_flow", "buy_count", "complete",
    )

    def __init__(self, created_slot, price, real_quote):
        self.created_slot = created_slot
        self.peak_price = price
        self.peak_slot = created_slot
        self.trough_price = price
        self.price = price
        self.real_quote = real_quote
        self.trades = 0
        self.flow = deque()
        self.buy_flow = 0
        self.sell_flow = 0
        self.buy_count = 0
        self.complete = False

    def note_price(self, slot, price, real_quote):
        self.price = price
        self.real_quote = real_quote
        if price > self.peak_price:
            self.peak_price = price
            self.peak_slot = slot
            self.trough_price = price
        elif price < self.trough_price:
            self.trough_price = price

    def note_trade(self, slot, is_buy, amount, user):
        self.trades += 1
        self.flow.append((slot, is_buy, amount, user))
        if is_buy:
            self.buy_flow += amount
            self.buy_count += 1
        else:
            self.sell_flow += amount
        while self.flow and slot - self.flow[0][0] > FLOW_WINDOW:
            _, old_buy, old_amount, _ = self.flow.popleft()
            if old_buy:
                self.buy_flow -= old_amount
                self.buy_count -= 1
            else:
                self.sell_flow -= old_amount

    def unique_buyers(self):
        return len({user for _, is_buy, _, user in self.flow if is_buy})


class Bot:
    def __init__(self, hello):
        caps = hello.get("caps", {})
        self.max_open = int(caps.get("max_open_positions", 5))
        self.max_orders = int(caps.get("max_orders_per_batch", 16))
        self.cap_bps = int(caps.get("max_order_bps_of_real_reserve", 100))
        fees = hello.get("fees", {})
        self.tx_fee = int(fees.get("base_fee_lamports", 5000)) + int(
            fees.get("priority_fee_lamports", 100000))
        self.coins = {}
        self.bought = set()
        self.pending_buy = set()
        self.pending_sell = set()
        self.entry = {}  # mint -> (fill_slot, entry_price)
        self.counter = 0

    def next_id(self):
        self.counter += 1
        return "o%d" % self.counter

    def apply_fills(self, fills):
        for fill in fills:
            mint = fill["mint"]
            if fill["side"] == "buy":
                self.pending_buy.discard(mint)
                if fill["status"] == "filled":
                    tokens = int(fill["token_amount"])
                    net = int(fill["quote_lamports"]) - int(fill["fee_lamports"])
                    if tokens > 0:
                        self.entry[mint] = (int(fill["slot"]), net / tokens)
                else:
                    # Failed or rejected: the coin may qualify again later.
                    self.bought.discard(mint)
            else:
                self.pending_sell.discard(mint)
                if fill["status"] == "filled":
                    self.entry.pop(mint, None)

    def apply_events(self, events):
        """Fold events in; return mints traded, in first-traded order."""
        traded = []
        seen = set()
        for event in events:
            kind = event.get("event")
            mint = event.get("mint")
            slot = int(event.get("slot", 0))
            if kind == "CreateEvent":
                vq = int(event["virtual_quote_reserves"])
                vt = int(event["virtual_token_reserves"])
                if vt > 0:
                    self.coins[mint] = Coin(slot, vq / vt, 0)
            elif kind == "TradeEvent":
                vq = int(event["virtual_quote_reserves"])
                vt = int(event["virtual_token_reserves"])
                real = int(event["real_quote_reserves"])
                coin = self.coins.get(mint)
                if coin is None:
                    if vt <= 0:
                        continue
                    coin = Coin(slot, vq / vt, real)
                    self.coins[mint] = coin
                if vt > 0:
                    coin.note_price(slot, vq / vt, real)
                coin.note_trade(
                    slot, bool(event.get("is_buy")),
                    int(event.get("quote_amount", 0)),
                    event.get("user", ""))
                if mint not in seen:
                    seen.add(mint)
                    traded.append(mint)
            elif kind == "CompleteEvent":
                coin = self.coins.get(mint)
                if coin is not None:
                    coin.complete = True
        return traded

    def apply_marks(self, marks):
        for mark in marks:
            coin = self.coins.get(mark["mint"])
            if coin is None:
                continue
            vq = int(mark["virtual_quote_reserves"])
            vt = int(mark["virtual_token_reserves"])
            if vt > 0:
                # Marks carry our own impact; only refresh the price used
                # for exits, never the peak/trough history.
                coin.price = vq / vt
                coin.real_quote = int(mark["real_quote_reserves"])

    def decide(self, batch):
        slot = int(batch["slot"])
        self.apply_fills(batch.get("fills", []))
        traded = self.apply_events(batch.get("events", []))
        self.apply_marks(batch.get("marks", []))
        account = batch.get("account", {})
        cash = int(account.get("cash_lamports", 0))
        positions = {}
        for pos in account.get("positions", []):
            tokens = int(pos["token_amount"])
            if tokens > 0:
                positions[pos["mint"]] = tokens

        orders = []

        # Exits first: take-profit, stop-loss, or maximum holding time.
        for mint in sorted(positions):
            if mint in self.pending_sell or len(orders) >= self.max_orders:
                continue
            coin = self.coins.get(mint)
            entry = self.entry.get(mint)
            if coin is None or entry is None or coin.complete:
                continue
            fill_slot, entry_price = entry[0], entry[1]
            if entry_price <= 0:
                continue
            ratio = coin.price / entry_price
            if (ratio >= 1.0 + TAKE_PROFIT or ratio <= 1.0 - STOP_LOSS
                    or slot - fill_slot >= MAX_HOLD_SLOTS):
                orders.append({
                    "side": "sell",
                    "client_id": self.next_id(),
                    "mint": mint,
                    "token_amount": str(positions[mint]),
                    "max_slippage_bps": SLIPPAGE_BPS,
                })
                self.pending_sell.add(mint)

        # Entries, in the order the coins traded this slot.
        open_count = len(positions) + len(self.pending_buy)
        for mint in traded:
            if len(orders) >= self.max_orders or open_count >= self.max_open:
                break
            if mint in self.bought or mint in positions:
                continue
            coin = self.coins.get(mint)
            if coin is None or coin.complete:
                continue
            age = slot - coin.created_slot
            if age < MIN_AGE_SLOTS or age > MAX_AGE_SLOTS:
                continue
            if coin.real_quote < MIN_REAL_LAMPORTS:
                continue
            if coin.trades < MIN_TRADES:
                continue
            if slot - coin.peak_slot > PEAK_MAX_AGE:
                continue
            if coin.peak_price <= 0 or coin.trough_price <= 0:
                continue
            dip = 1.0 - coin.price / coin.peak_price
            if dip < DIP_MIN or dip > DIP_MAX:
                continue
            if coin.price / coin.trough_price - 1.0 < RECOVERY_MIN:
                continue
            if coin.buy_flow < MIN_BUY_FLOW_LAMPORTS:
                continue
            if coin.buy_flow < FLOW_RATIO * coin.sell_flow:
                continue
            if coin.buy_flow < MIN_BUY_FLOW_OF_REAL * coin.real_quote:
                continue
            if coin.buy_count < MIN_BUY_COUNT:
                continue
            if coin.unique_buyers() < MIN_UNIQUE_BUYERS:
                continue
            cap = coin.real_quote * self.cap_bps // 10_000
            size = min(TARGET_SIZE_LAMPORTS, cap * 95 // 100)
            if size < MIN_SIZE_LAMPORTS or cash < size + self.tx_fee:
                continue
            orders.append({
                "side": "buy",
                "client_id": self.next_id(),
                "mint": mint,
                "quote_lamports": str(size),
                "max_slippage_bps": SLIPPAGE_BPS,
            })
            self.bought.add(mint)
            self.pending_buy.add(mint)
            cash -= size + self.tx_fee
            open_count += 1
        return orders


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch":
            if bot is None:
                bot = Bot({})
            orders = bot.decide(msg)
            out.write(json.dumps(
                {"type": "reply", "seq": msg["seq"], "orders": orders},
                separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
