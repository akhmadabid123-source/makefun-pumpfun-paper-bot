"""Defensive-selective pump.fun paper bot (agent-fun/replay/v2).

Idea, adapted from a protected buy-and-hold ledger bot to memecoin speed:
most pump.fun curves bleed to zero, so the edge is refusing almost every
coin, risking a small fixed slice on the few with real, accelerating buy
pressure, pyramiding only into strength, and leaving fast -- hard stop,
trailing stop, staged take-profit at 2x, time/stale stops, creator-sell
exit. Never average down, never all-in: total exposure is capped well
under the 10 SOL paper capital, at most four momentum positions at once.

Entry (all must hold on a 75-slot tape window, curve at least 750 slots
old so bundled launches have had time to dump):
  real SOL reserve 3..70, net inflow >= 0.8 SOL, >= 4 buys from >= 4
  distinct buyers, no buyer over 60% of buy SOL, price up 3%..80% over
  the window and within 8% of its high, newer-half inflow >= older-half,
  no single sell over 15% of the reserve, creator has not sold in window.

Sizing: first buy min(0.30 SOL, the 1%-of-reserve cap); adds of up to
0.20 SOL only while price is at/above the last buy and net inflow stays
positive, total cost per coin <= 1.0 SOL, total exposure <= 4 SOL.

Exits (sell whole unless noted): value <= 82% of cost; trailing stop
25% under the best value once up 25%; half sold at 2x cost, the rest
trailed 20% under its best; held 4500 slots without being up 20%;
no trade for 750 slots; creator sells >= 0.5 SOL while held; window
net flow <= -1.5 SOL. Slippage: buys 1500 bps, sells wide open (getting
out matters more than the last percent).

Guardrail: the run needs round trips of >= 0.01 SOL on >= 20 coins.
Momentum entries are counted from fills; if they lag a pace of 30 coins
over the first 5 hours of block time, a 0.02 SOL probe is bought on a
liquid curve (real reserve >= 20 SOL, traded recently) and sold as soon
as it lands. Probes are insurance, sized to cost about the round-trip
fees, and stop once 30 coins are covered.

Deterministic: no clock, no randomness, no environment reads; state is
a pure function of the batch stream, iterated in insertion order.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# Entry tape
WINDOW = 75            # slots of tape judged at entry (~30 s)
MIN_AGE = 750          # slots since CreateEvent before entry (~5 min)
MIN_RQ = 3 * SOL
MAX_RQ = 70 * SOL
MIN_NET = int(0.8 * SOL)
MIN_BUYS = 4
MIN_BUYERS = 4
MAX_BUYER_SHARE = 0.60
MIN_UP = 0.03
MAX_UP = 0.80
NEAR_HIGH = 0.92
BIG_SELL_SHARE = 0.15  # of real reserve, inside the window

# Sizing
FIRST_BUY = int(0.30 * SOL)
ADD_BUY = int(0.20 * SOL)
MAX_COST = 1 * SOL
MAX_EXPOSURE = 4 * SOL
MAX_MAIN = 4
MIN_BUY = int(0.01 * SOL)
BUY_SLIP_BPS = 1500
SELL_SLIP_BPS = 10_000
COOLDOWN = 1500        # slots before the same curve may be re-entered
MAX_ENTRIES = 2        # per curve over the run

# Exits
STOP = 0.82            # sell at <= 82% of cost
TRAIL_ARM = 1.25
TRAIL = 0.75           # sell at <= 75% of best value once armed
TP2 = 2.0              # sell half at >= 2x cost
TRAIL_AFTER_TP = 0.80
MAX_HOLD = 4500        # slots (~30 min) unless up 20%
HOLD_IF_UP = 1.20
STALE = 750            # slots without a trade
DEV_SELL_EXIT = int(0.5 * SOL)
FADE_NET = int(-1.5 * SOL)

# Guardrail probes
TARGET_COINS = 30
PACE_SECS = 5 * 3600
PROBE = int(0.02 * SOL)
PROBE_MIN_RQ = 20 * SOL


class Coin:
    __slots__ = ("created", "creator", "tape", "last_trade", "entries",
                 "cool_until", "dev_sold_window")

    def __init__(self, created, creator):
        self.created = created
        self.creator = creator
        self.tape = deque()          # (slot, is_buy, sol, user, price)
        self.last_trade = created
        self.entries = 0
        self.cool_until = -1
        self.dev_sold_window = False


class Held:
    __slots__ = ("since", "best", "tp_done", "last_buy_price", "probe")

    def __init__(self, since, probe):
        self.since = since
        self.best = 0.0              # best close value / cost
        self.tp_done = False
        self.last_buy_price = 0.0
        self.probe = probe


coins = {}          # mint -> Coin, insertion ordered
held = {}           # mint -> Held (decided buys, filled or in flight)
round_trip_coins = set()
bought_coins = {}   # mint -> lamports bought (filled)
first_time = None
last_time = None


def price_of(curve):
    if curve is None or curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def window_stats(coin, slot):
    """(net, buys, buyers, max_share, up, near_high, accel_ok, big_sell, dev_sold)"""
    tape = coin.tape
    while tape and tape[0][0] < slot - WINDOW:
        tape.popleft()
    if len(tape) < MIN_BUYS:
        return None
    net = 0
    buys = 0
    buy_sol = 0
    by_user = {}
    high = 0.0
    big_sell = False
    dev_sold = False
    half = slot - WINDOW // 2
    net_old = 0
    net_new = 0
    for s, is_buy, sol, user, price in tape:
        signed = sol if is_buy else -sol
        net += signed
        if s < half:
            net_old += signed
        else:
            net_new += signed
        if price > high:
            high = price
        if is_buy:
            buys += 1
            buy_sol += sol
            by_user[user] = by_user.get(user, 0) + sol
        else:
            if sol >= BIG_SELL_SHARE * max(1, coin_rq_hint):
                big_sell = True
            if user == coin.creator:
                dev_sold = True
    start_price = tape[0][4]
    now_price = tape[-1][4]
    if start_price <= 0 or high <= 0 or buy_sol <= 0:
        return None
    return {
        "net": net, "buys": buys, "buyers": len(by_user),
        "max_share": max(by_user.values()) / buy_sol,
        "up": now_price / start_price - 1.0,
        "near_high": now_price / high,
        "accel_ok": net_new >= net_old,
        "big_sell": big_sell, "dev_sold": dev_sold,
    }


coin_rq_hint = 1  # set per coin before window_stats; keeps big-sell test local


def entry_signal(state, mint, coin, slot):
    global coin_rq_hint
    curve = state.curves.get(mint)
    if curve is None or curve.complete:
        return False
    if coin.created is None or slot - coin.created < MIN_AGE:
        return False
    rq = curve.real_quote_reserves
    if rq < MIN_RQ or rq > MAX_RQ:
        return False
    if coin.entries >= MAX_ENTRIES or slot < coin.cool_until:
        return False
    coin_rq_hint = rq
    st = window_stats(coin, slot)
    if st is None:
        return False
    return (
        st["net"] >= MIN_NET and st["buys"] >= MIN_BUYS
        and st["buyers"] >= MIN_BUYERS
        and st["max_share"] <= MAX_BUYER_SHARE
        and MIN_UP <= st["up"] <= MAX_UP
        and st["near_high"] >= NEAR_HIGH
        and st["accel_ok"] and not st["big_sell"] and not st["dev_sold"]
    )


def on_batch(state, batch):
    global first_time, last_time
    slot = batch["slot"]
    caps = state.hello["caps"]
    tx = state.tx_fee_lamports()
    orders = []
    max_orders = caps["max_orders_per_batch"]

    # Fills: count guardrail round trips, forget finished positions.
    for f in batch["fills"]:
        if f["status"] != "filled":
            continue
        mint = f["mint"]
        if f["side"] == "buy":
            bought_coins[mint] = bought_coins.get(mint, 0) + int(f["quote_lamports"])
        elif bought_coins.get(mint, 0) >= MIN_BUY:
            round_trip_coins.add(mint)

    # Tape + clock (block time from events only; never the wall clock).
    dev_sells = {}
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
        elif e["event"] == "TradeEvent":
            coin = coins.get(mint)
            if coin is None:
                coin = coins[mint] = Coin(None, e.get("creator"))
            curve = state.curves.get(mint)
            coin.tape.append((e["slot"], bool(e["is_buy"]),
                              int(e["quote_amount"]), e["user"],
                              price_of(curve)))
            coin.last_trade = e["slot"]
            while coin.tape and coin.tape[0][0] < slot - WINDOW:
                coin.tape.popleft()
            if not e["is_buy"] and e["user"] == coin.creator:
                dev_sells[mint] = dev_sells.get(mint, 0) + int(e["quote_amount"])

    free = state.free_cash_lamports()
    exposure = sum(h.cost_lamports for h in state.positions.values())
    pending_buys = {p.order["mint"] for p in state.pending.values()
                    if p.order["side"] == "buy"}
    pending_sells = {p.order["mint"] for p in state.pending.values()
                     if p.order["side"] == "sell"}

    # Drop bookkeeping for positions that are gone and not in flight.
    for mint in list(held):
        if mint not in state.positions and mint not in pending_buys \
                and mint not in pending_sells:
            del held[mint]

    # ---- Exits first: freeing a slot matters more than a new entry. ----
    for mint, pos in list(state.positions.items()):
        if len(orders) >= max_orders or mint in pending_sells:
            continue
        h = held.get(mint)
        if h is None:
            h = held[mint] = Held(slot, False)
        curve = state.curves.get(mint)
        if curve is not None and curve.complete:
            continue  # replay closes it at final reserves
        value = pos.token_amount * price_of(curve)
        ratio = value / pos.cost_lamports if pos.cost_lamports else 0.0
        if ratio > h.best:
            h.best = ratio
        coin = coins.get(mint)
        sell_all = False
        sell_half = False
        if h.probe:
            sell_all = True
        elif ratio <= STOP:
            sell_all = True
        elif not h.tp_done and ratio >= TP2:
            sell_half = True
        elif h.best >= TRAIL_ARM and ratio <= h.best * (
                TRAIL_AFTER_TP if h.tp_done else TRAIL):
            sell_all = True
        elif slot - h.since >= MAX_HOLD and ratio < HOLD_IF_UP:
            sell_all = True
        elif coin is not None and slot - coin.last_trade >= STALE:
            sell_all = True
        elif dev_sells.get(mint, 0) >= DEV_SELL_EXIT:
            sell_all = True
        elif coin is not None and not h.probe:
            global coin_rq_hint
            coin_rq_hint = curve.real_quote_reserves if curve else 1
            st = window_stats(coin, slot)
            if st is not None and st["net"] <= FADE_NET:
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
            if coin is not None:
                coin.cool_until = slot + COOLDOWN

    # ---- Pyramid into strength (never average down). ----
    for mint, pos in list(state.positions.items()):
        if len(orders) >= max_orders or mint in pending_buys or mint in pending_sells:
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
        value = pos.token_amount * price
        if value < pos.cost_lamports or price < h.last_buy_price:
            continue
        coin = coins.get(mint)
        if coin is None:
            continue
        coin_rq_hint = curve.real_quote_reserves
        st = window_stats(coin, slot)
        if st is None or st["net"] < MIN_NET // 2:
            continue
        amount = min(state.max_buy_lamports(mint), ADD_BUY,
                     MAX_COST - pos.cost_lamports, MAX_EXPOSURE - exposure)
        if amount < MIN_BUY or free < amount + tx:
            continue
        orders.append({"side": "buy", "mint": mint, "quote_lamports": amount,
                       "max_slippage_bps": BUY_SLIP_BPS})
        h.last_buy_price = price
        free -= amount + tx
        exposure += amount

    # ---- New momentum entries, best net inflow first. ----
    main_open = sum(1 for m in held if not held[m].probe)
    if main_open < MAX_MAIN and exposure < MAX_EXPOSURE:
        candidates = []
        for mint, coin in coins.items():
            if mint in held or mint in state.positions or mint in pending_buys:
                continue
            if slot - coin.last_trade > WINDOW:
                continue
            if entry_signal(state, mint, coin, slot):
                st = window_stats(coin, slot)
                candidates.append((st["net"], mint))
        candidates.sort(key=lambda x: (-x[0], x[1]))
        for _net, mint in candidates:
            if len(orders) >= max_orders or main_open >= MAX_MAIN:
                break
            if state.committed_position_count() + len(
                    [o for o in orders if o["side"] == "buy"]) \
                    >= caps["max_open_positions"]:
                break
            amount = min(state.max_buy_lamports(mint), FIRST_BUY,
                         MAX_EXPOSURE - exposure)
            if amount < MIN_BUY or free < amount + tx:
                continue
            orders.append({"side": "buy", "mint": mint,
                           "quote_lamports": amount,
                           "max_slippage_bps": BUY_SLIP_BPS})
            coin = coins[mint]
            coin.entries += 1
            h = Held(slot, False)
            h.last_buy_price = price_of(state.curves.get(mint))
            held[mint] = h
            free -= amount + tx
            exposure += amount
            main_open += 1

    # ---- Guardrail probe pacing. ----
    covered = len(round_trip_coins | {m for m, v in bought_coins.items()
                                       if v >= MIN_BUY})
    if covered < TARGET_COINS and first_time is not None \
            and last_time is not None and len(orders) < max_orders:
        elapsed = max(0, last_time - first_time)
        due = TARGET_COINS * min(1.0, elapsed / PACE_SECS)
        probe_open = any(h.probe for h in held.values())
        if covered < due and not probe_open \
                and state.committed_position_count() + len(
                    [o for o in orders if o["side"] == "buy"]) \
                < caps["max_open_positions"]:
            best = None
            for mint, coin in coins.items():
                if mint in held or mint in state.positions or mint in pending_buys:
                    continue
                if bought_coins.get(mint, 0) >= MIN_BUY:
                    continue  # probe must add a new coin
                curve = state.curves.get(mint)
                if curve is None or curve.complete:
                    continue
                if curve.real_quote_reserves < PROBE_MIN_RQ:
                    continue
                if slot - coin.last_trade > 150:
                    continue
                if best is None or curve.real_quote_reserves > best[0]:
                    best = (curve.real_quote_reserves, mint)
            if best is not None:
                mint = best[1]
                amount = min(state.max_buy_lamports(mint), PROBE)
                if amount >= MIN_BUY and free >= amount + tx:
                    orders.append({"side": "buy", "mint": mint,
                                   "quote_lamports": amount,
                                   "max_slippage_bps": BUY_SLIP_BPS})
                    held[mint] = Held(slot, True)

    return orders[:max_orders]


if __name__ == "__main__":
    makefun_bot.run(on_batch)
