"""Defensive-selective pump.fun paper bot (agent-fun/replay/v2).

Evidence from the kit's dev window drove this design: mature-curve
momentum entries (buying after a pump is visible) and the house pilot
bots all lost heavily there, because by then the bot is exit liquidity
and curve fees (~1.25% each way) compound over many round trips. The
one distribution with positive mean forward return was the first slots
after creation, and it is heavily skewed: most launches die, a few run
many multiples. So this bot snipes selectively and small, then lets
runners run instead of taking a small fixed profit.

Entry, decided within MAX_AGE slots of the CreateEvent:
  real SOL reserve at least MIN_RQ (someone real is in), at most
  MAX_BUYERS distinct non-creator buyers so far (a launch bundled by
  many wallets in its first slots is usually a cluster waiting to
  dump), creator has not sold, creator's own buy at most MAX_DEV_BUY,
  price run-up from creation at most MAX_RUNUP. First buy is small:
  min(FIRST_BUY, the 1%-of-reserve cap).

Pyramid only into strength: while the price is at or above the last
buy's price and the reserve is still growing, add up to MAX_COST per
coin. Never average down. At most five positions, total exposure
capped at MAX_EXPOSURE of the 10 SOL paper capital.

Exits: hard stop at STOP of cost; half sold at TP2 x cost; trailing
stop TRAIL under the best value once up TRAIL_ARM; creator sells
while held -> out at once; time stop MAX_HOLD slots; stale curve
(no trade STALE slots) -> out. Sells go wide-open on slippage:
getting out matters more than the last percent. A curve that
completes is closed by the replay at its final reserves.

Guardrail: round trips of >= 0.01 SOL on >= 20 coins. Sniper entries
usually cover this; if covered coins lag a pace of TARGET_COINS over
the first PACE_SECS of block time, a tiny probe is bought on a liquid
curve and sold as soon as it lands.

Deterministic: no clock, no randomness, no environment reads; state
is a pure function of the batch stream, iterated in insertion order.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# Entry (first slots after creation)
MAX_AGE = 3
MIN_RQ = int(0.5 * SOL)
MAX_RQ = 30 * SOL
MAX_BUYERS = 3
MAX_DEV_BUY = int(2.5 * SOL)
MAX_RUNUP = 2.0          # price vs creation price, minus 1
CREATE_PRICE = 30_000_000_000 / 1_073_000_000_000_000

# Sizing
FIRST_BUY = int(0.05 * SOL)
ADD_BUY = int(0.05 * SOL)
MAX_COST = int(0.30 * SOL)
MAX_EXPOSURE = 2 * SOL
MIN_BUY = int(0.005 * SOL)
BUY_SLIP_BPS = 10_000
SELL_SLIP_BPS = 10_000

# Exits
STOP = 0.75              # sell at <= 75% of cost
TP2 = 2.0                # sell half at >= 2x cost
TRAIL_ARM = 1.5
TRAIL = 0.65             # sell at <= 65% of best value once armed
MAX_HOLD = 1500          # slots (~10 min)
STALE = 375              # slots without a trade

# Guardrail probes
TARGET_COINS = 30
PACE_SECS = 5 * 3600
PROBE = int(0.02 * SOL)
PROBE_MIN_RQ = 20 * SOL
ROUND_TRIP_MIN = int(0.01 * SOL)


class Coin:
    __slots__ = ("created", "creator", "buyers", "dev_buy", "dev_sold",
                 "last_trade", "decided", "peak_rq")

    def __init__(self, created, creator):
        self.created = created
        self.creator = creator
        self.buyers = set()
        self.dev_buy = 0
        self.dev_sold = False
        self.last_trade = created
        self.decided = False
        self.peak_rq = 0


class Held:
    __slots__ = ("since", "best", "tp_done", "last_buy_price", "probe")

    def __init__(self, since, probe):
        self.since = since
        self.best = 0.0
        self.tp_done = False
        self.last_buy_price = 0.0
        self.probe = probe


coins = {}
held = {}
bought_coins = {}
round_trip_coins = set()
first_time = None
last_time = None


def price_of(curve):
    if curve is None or curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def on_batch(state, batch):
    global first_time, last_time
    slot = batch["slot"]
    caps = state.hello["caps"]
    tx = state.tx_fee_lamports()
    orders = []
    max_orders = caps["max_orders_per_batch"]

    for f in batch["fills"]:
        if f["status"] != "filled":
            continue
        mint = f["mint"]
        if f["side"] == "buy":
            bought_coins[mint] = bought_coins.get(mint, 0) + int(f["quote_lamports"])
        elif bought_coins.get(mint, 0) >= ROUND_TRIP_MIN:
            round_trip_coins.add(mint)

    dev_sells = set()
    fresh = []
    for e in batch["events"]:
        bt = e.get("block_time")
        if bt is not None:
            if first_time is None:
                first_time = bt
            if last_time is None or bt > last_time:
                last_time = bt
        mint = e["mint"]
        if e["event"] == "CreateEvent":
            if mint not in coins:
                coins[mint] = Coin(e["slot"], e.get("creator"))
                fresh.append(mint)
        elif e["event"] == "TradeEvent":
            coin = coins.get(mint)
            if coin is None:
                coin = coins[mint] = Coin(None, e.get("creator"))
            coin.last_trade = e["slot"]
            amount = int(e["quote_amount"])
            if e["is_buy"]:
                if e["user"] == coin.creator:
                    coin.dev_buy += amount
                else:
                    coin.buyers.add(e["user"])
            elif e["user"] == coin.creator:
                coin.dev_sold = True
                dev_sells.add(mint)

    free = state.free_cash_lamports()
    exposure = sum(h.cost_lamports for h in state.positions.values())
    pending_buys = {p.order["mint"] for p in state.pending.values()
                    if p.order["side"] == "buy"}
    pending_sells = {p.order["mint"] for p in state.pending.values()
                     if p.order["side"] == "sell"}
    for mint in list(held):
        if mint not in state.positions and mint not in pending_buys \
                and mint not in pending_sells:
            del held[mint]

    # ---- Exits first. ----
    for mint, pos in list(state.positions.items()):
        if len(orders) >= max_orders or mint in pending_sells:
            continue
        h = held.get(mint)
        if h is None:
            h = held[mint] = Held(slot, False)
        curve = state.curves.get(mint)
        if curve is not None and curve.complete:
            continue
        ratio = pos.token_amount * price_of(curve) / pos.cost_lamports \
            if pos.cost_lamports else 0.0
        if ratio > h.best:
            h.best = ratio
        coin = coins.get(mint)
        sell_all = False
        sell_half = False
        if h.probe or ratio <= STOP:
            sell_all = True
        elif not h.tp_done and ratio >= TP2:
            sell_half = True
        elif h.best >= TRAIL_ARM and ratio <= h.best * TRAIL:
            sell_all = True
        elif mint in dev_sells:
            sell_all = True
        elif slot - h.since >= MAX_HOLD:
            sell_all = True
        elif coin is not None and coin.last_trade is not None \
                and slot - coin.last_trade >= STALE:
            sell_all = True
        if sell_half and pos.token_amount >= 2:
            orders.append({"side": "sell", "mint": mint,
                           "token_amount": pos.token_amount // 2,
                           "max_slippage_bps": SELL_SLIP_BPS})
            h.tp_done = True
            free -= tx
        elif sell_all:
            orders.append({"side": "sell", "mint": mint,
                           "token_amount": pos.token_amount,
                           "max_slippage_bps": SELL_SLIP_BPS})
            free -= tx

    # ---- Pyramid into strength only. ----
    for mint, pos in list(state.positions.items()):
        if len(orders) >= max_orders or mint in pending_buys \
                or mint in pending_sells:
            continue
        h = held.get(mint)
        if h is None or h.probe or h.tp_done:
            continue
        if pos.cost_lamports >= MAX_COST or exposure >= MAX_EXPOSURE:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        price = price_of(curve)
        if price < h.last_buy_price:
            continue
        coin = coins.get(mint)
        if coin is None or curve.real_quote_reserves < coin.peak_rq:
            continue
        amount = min(state.max_buy_lamports(mint), ADD_BUY,
                     MAX_COST - pos.cost_lamports, MAX_EXPOSURE - exposure)
        if amount < MIN_BUY or free < amount + tx:
            continue
        orders.append({"side": "buy", "mint": mint, "quote_lamports": amount,
                       "max_slippage_bps": BUY_SLIP_BPS})
        h.last_buy_price = price
        coin.peak_rq = curve.real_quote_reserves
        free -= amount + tx
        exposure += amount

    # ---- Fresh launches: decide once, within MAX_AGE slots. ----
    for mint, coin in list(coins.items()):
        if len(orders) >= max_orders:
            break
        if coin.decided or coin.created is None:
            continue
        age = slot - coin.created
        if age > MAX_AGE:
            coin.decided = True
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        rq = curve.real_quote_reserves
        if rq < MIN_RQ:
            continue  # may still qualify on a later batch within MAX_AGE
        coin.decided = True
        if rq > MAX_RQ or coin.dev_sold or coin.dev_buy > MAX_DEV_BUY:
            continue
        if len(coin.buyers) > MAX_BUYERS:
            continue
        if price_of(curve) / CREATE_PRICE - 1.0 > MAX_RUNUP:
            continue
        if mint in held or mint in state.positions or mint in pending_buys:
            continue
        if state.committed_position_count() + len(
                [o for o in orders if o["side"] == "buy"]) \
                >= caps["max_open_positions"]:
            continue
        if exposure >= MAX_EXPOSURE:
            continue
        amount = min(state.max_buy_lamports(mint), FIRST_BUY,
                     MAX_EXPOSURE - exposure)
        if amount < MIN_BUY or free < amount + tx:
            continue
        orders.append({"side": "buy", "mint": mint, "quote_lamports": amount,
                       "max_slippage_bps": BUY_SLIP_BPS})
        h = Held(slot, False)
        h.last_buy_price = price_of(curve)
        held[mint] = h
        coin.peak_rq = rq
        free -= amount + tx
        exposure += amount

    # ---- Guardrail probe pacing. ----
    covered = len(round_trip_coins | {m for m, v in bought_coins.items()
                                       if v >= ROUND_TRIP_MIN})
    if covered < TARGET_COINS and first_time is not None \
            and last_time is not None and len(orders) < max_orders:
        elapsed = max(0, last_time - first_time)
        due = TARGET_COINS * min(1.0, elapsed / PACE_SECS)
        if covered < due and not any(h.probe for h in held.values()) \
                and state.committed_position_count() + len(
                    [o for o in orders if o["side"] == "buy"]) \
                < caps["max_open_positions"]:
            best = None
            for mint, coin in coins.items():
                if mint in held or mint in state.positions or mint in pending_buys:
                    continue
                if bought_coins.get(mint, 0) >= ROUND_TRIP_MIN:
                    continue
                curve = state.curves.get(mint)
                if curve is None or curve.complete:
                    continue
                if curve.real_quote_reserves < PROBE_MIN_RQ:
                    continue
                if coin.last_trade is None or slot - coin.last_trade > 150:
                    continue
                if best is None or curve.real_quote_reserves > best[0]:
                    best = (curve.real_quote_reserves, mint)
            if best is not None:
                amount = min(state.max_buy_lamports(best[1]), PROBE)
                if amount >= ROUND_TRIP_MIN and free >= amount + tx:
                    orders.append({"side": "buy", "mint": best[1],
                                   "quote_lamports": amount,
                                   "max_slippage_bps": BUY_SLIP_BPS})
                    held[best[1]] = Held(slot, True)

    return orders[:max_orders]


if __name__ == "__main__":
    makefun_bot.run(on_batch)
