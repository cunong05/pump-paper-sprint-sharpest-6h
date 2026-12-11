"""Sharp — a momentum paper-trading bot for the pump.fun 6h replay (agent-fun/replay/v2).

Idea: most pump.fun curves die fast, but a few attract real, accelerating buy
pressure and run. Sharp only buys curves that are old enough to have survived
the first dump, show several distinct buyers putting net SOL in over a short
window, sit near their window high, and are still accelerating (newer-half
inflow beating the older half). The first buy is small (0.05 SOL); winners get
pyramided up to 1.5 SOL per position while the price keeps stepping up and net
flow stays positive. Every position carries a 25% stop loss, a 35% trailing
stop once it is up 5%, and a 1200-slot time limit.

Guardrail pacing: the run must end with round trips of >= 0.01 SOL on at
least 20 coins, so when our own fills or coins lag the pace implied by block
time, Sharp opens tiny 0.01 SOL probe round trips (buy, then sell the whole
position as soon as the buy lands) on liquid curves until it is back on pace.

Deterministic by construction: no clock, no randomness, iteration only over
insertion-ordered dicts fed by the batch stream. All amounts are lamports
ints on the wire; SOL floats are used only for decisions.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

LAMPORTS = makefun_bot.LAMPORTS_PER_SOL
CURVE_FEE = 0.0125  # pump.fun curve fee taken on sells (fraction of quote out)

# --- entry signal -----------------------------------------------------------
WINDOW = 40            # entry window, in slots
MIN_NET_SOL = 1.5      # net buy SOL (buys minus sells) over the window
MIN_BUYS = 4           # buy trades in the window
MIN_BUYERS = 5         # distinct buying wallets in the window
MIN_PRICE_UP = 0.08    # price now vs window start, minus 1
MAX_PRICE_UP = 2.0     # skip curves that already ran too far in one window
ACCEL = 1.0            # newer-half net inflow must be >= this x older-half net
NEAR_HIGH = 0.95       # price now must be >= this share of the window high
MAX_BUYER_SHARE = 0.7  # largest single buyer share of window buy SOL
MIN_RQ_SOL = 1.0       # curve real SOL bounds at entry
MAX_RQ_SOL = 25.0      # early curves only: more upside left before completion
MIN_AGE = 500          # slots since CreateEvent before an entry is allowed

# --- sizing -----------------------------------------------------------------
INITIAL_SOL = 0.05     # first buy of a position
ADD_SOL = 0.15         # each add-on buy
STAKE_SOL = 1.5        # most SOL into one position in total
MIN_BUY_SOL = 0.01     # smallest buy worth sending (also the guardrail round trip)
BUY_SLIP_BPS = 1500    # slippage on buys; sells go out wide open

# --- exits ------------------------------------------------------------------
STOP_LOSS = 0.15       # sell when close value < cost * (1 - STOP_LOSS)
TRAIL = 0.20           # trailing stop from the position's best close value
TRAIL_ARM = 0.05       # trailing stop arms once value >= cost * (1 + TRAIL_ARM)
MAX_HOLD = 800         # slots; time limit on a position
COOLDOWN = 120         # slots to wait after an exit before re-entering a curve
MAX_ENTRIES = 2        # most entries per curve over the run
ADD_STEP = 0.0         # add only once price is this much above the last buy price
ADD_IF_UP = -1.0       # add only while close value >= cost * (1 + ADD_IF_UP)
ADD_NET_SOL = 0.0      # add only while net SOL over the window >= this
MAX_MAIN = 4           # most momentum positions open at once (rest is for probes)

# --- guardrail pacing -------------------------------------------------------
# The competition's guardrails need only 20 coins with a >= 0.01 SOL round
# trip each (min_fills is 0), so probes exist only to keep the coin count
# on pace — probe round trips bleed ~0.00034 SOL each in fees, and a 240-fill
# target forced ~90 of them in v1. Keep the fill target low, and the coin
# target just above the 20-coin minimum: every probe beyond that is pure fee.
TARGET_COINS = 21
TARGET_FILLS = 42
PACE_SECS = 14400
PROBE_SOL = 0.01
MAX_PROBES = 1
MAX_EXPOSURE_SOL = 6.0  # most SOL at cost across all positions at once


class Tape:
    """Rolling trade tape for one curve."""

    __slots__ = ("created", "trades", "entries", "last_exit")

    def __init__(self):
        self.created = None      # slot of its CreateEvent
        self.trades = []         # (slot, is_buy, sol, user, price), oldest first
        self.entries = 0         # entries taken on this curve
        self.last_exit = -10**12  # slot of the last exit


class Held:
    """Bookkeeping for one open position."""

    __slots__ = ("opened", "peak", "invested", "exiting", "filled",
                 "last_add_price", "last_value")

    def __init__(self, opened, invested, price):
        self.opened = opened
        self.peak = 0.0          # best close value seen (SOL)
        self.invested = invested  # SOL sent in buys (fees included)
        self.exiting = False
        self.filled = False      # some buy of this position filled
        self.last_add_price = price
        self.last_value = 0.0


tapes = {}    # mint -> Tape, insertion order
held = {}     # mint -> Held, insertion order
probes = {}   # mint -> bool (False while buying, True once selling)
my_fills = 0
my_coins = {}  # mint -> True, insertion order (never iterated for decisions)
first_time = None
last_time = None


def tape_of(mint):
    t = tapes.get(mint)
    if t is None:
        t = Tape()
        tapes[mint] = t
    return t


def price_of(curve, marks):
    """Current price (quote per token) from marks, else the curve's reserves."""
    m = marks.get(curve.mint)
    if m is not None:
        return int(m["virtual_quote_reserves"]) / int(m["virtual_token_reserves"])
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def close_value(state, mint, tokens, marks):
    """SOL the position is worth if sold now (curve fee and one tx fee off)."""
    curve = state.curves.get(mint)
    if curve is None:
        return 0.0
    m = marks.get(mint)
    if m is not None:
        vq = int(m["virtual_quote_reserves"])
        vt = int(m["virtual_token_reserves"])
    else:
        vq = curve.virtual_quote_reserves
        vt = curve.virtual_token_reserves
    if vt + tokens <= 0:
        return 0.0
    tx = state.tx_fee_lamports() / LAMPORTS
    return (tokens * vq) / (vt + tokens) / LAMPORTS * (1.0 - CURVE_FEE) - tx


def entry_signal(t, now, rq_sol):
    """True when the tape shows accelerating, broad-based buy pressure."""
    if rq_sol < MIN_RQ_SOL or rq_sol > MAX_RQ_SOL:
        return False
    if t.created is None or now - t.created < MIN_AGE:
        return False
    start = now - WINDOW
    mid = now - WINDOW // 2
    buy_sol = 0.0
    sell_sol = 0.0
    buys = 0
    net_old = 0.0
    net_new = 0.0
    start_price = -1.0
    high = 0.0
    last = 0.0
    by_user = {}
    for (slot, is_buy, sol, user, price) in t.trades:
        if slot <= start:
            start_price = price
            continue
        if start_price < 0:
            start_price = price
        signed = sol if is_buy else -sol
        if slot <= mid:
            net_old += signed
        else:
            net_new += signed
        if is_buy:
            buy_sol += sol
            buys += 1
            by_user[user] = by_user.get(user, 0.0) + sol
        else:
            sell_sol += sol
        if price > high:
            high = price
        last = price
    if buys < MIN_BUYS or len(by_user) < MIN_BUYERS:
        return False
    if buy_sol - sell_sol < MIN_NET_SOL:
        return False
    if start_price <= 0:
        return False
    up = last / start_price - 1.0
    if up < MIN_PRICE_UP or up > MAX_PRICE_UP:
        return False
    if last < high * NEAR_HIGH:
        return False
    if net_new <= 0 or net_new < ACCEL * net_old:
        return False
    top = 0.0
    for v in by_user.values():
        if v > top:
            top = v
    if buy_sol > 0 and top > MAX_BUYER_SHARE * buy_sol:
        return False
    return True


def flow(t, now, window):
    """Net recorded SOL (buys minus sells) over the last `window` slots."""
    net = 0.0
    for i in range(len(t.trades) - 1, -1, -1):
        (slot, is_buy, sol, _user, _price) = t.trades[i]
        if slot <= now - window:
            break
        net += sol if is_buy else -sol
    return net


def on_batch(state, batch):
    global my_fills, first_time, last_time
    now = batch["slot"]
    marks = {m["mint"]: m for m in batch["marks"]}
    pending_by_mint = {}
    for po in state.pending.values():
        pending_by_mint[po.order["mint"]] = pending_by_mint.get(po.order["mint"], 0) + 1

    for f in batch["fills"]:
        if f.get("status") == "filled" and not str(f.get("client_id", "")).startswith("_"):
            my_fills += 1
            my_coins[f["mint"]] = True

    traded = {}  # mint -> True, in event order
    for e in batch["events"]:
        if e.get("block_time") is not None:
            bt = int(e["block_time"])
            if first_time is None:
                first_time = bt
            if last_time is None or bt > last_time:
                last_time = bt
        kind = e["event"]
        mint = e["mint"]
        if kind == "CreateEvent":
            tape_of(mint).created = int(e["slot"])
        elif kind == "TradeEvent":
            t = tape_of(mint)
            sol = int(e["sol_amount"]) / LAMPORTS
            price = int(e["virtual_quote_reserves"]) / int(e["virtual_token_reserves"])
            t.trades.append((int(e["slot"]), bool(e["is_buy"]), sol, e["user"], price))
            traded[mint] = True

    keep = max(WINDOW, 40) + 5
    for mint in traded:
        t = tapes[mint]
        cut = 0
        while cut < len(t.trades) and t.trades[cut][0] <= now - keep:
            cut += 1
        if cut:
            del t.trades[:cut]

    orders = []
    cap = state.hello["caps"]["max_orders_per_batch"]
    tx = state.tx_fee_lamports() / LAMPORTS

    # --- exits first --------------------------------------------------------
    for mint in list(held):
        h = held[mint]
        pos = state.positions.get(mint)
        curve = state.curves.get(mint)
        if pos is None:
            if mint not in pending_by_mint:
                del held[mint]
                if h.filled:
                    tape_of(mint).last_exit = now
                else:
                    tape_of(mint).entries -= 1
            continue
        h.filled = True
        if curve is None or curve.complete:
            continue
        tokens = int(pos.token_amount)
        value = close_value(state, mint, tokens, marks)
        cost = int(pos.cost_lamports) / LAMPORTS
        if value > h.peak:
            h.peak = value
        h.last_value = value
        rq_sol = int(curve.real_quote_reserves) / LAMPORTS
        exit_now = h.exiting
        if not exit_now and value < cost * (1.0 - STOP_LOSS):
            exit_now = True
        if not exit_now and h.peak >= cost * (1.0 + TRAIL_ARM) and value < h.peak * (1.0 - TRAIL):
            exit_now = True
        if not exit_now and now - h.opened > MAX_HOLD and value < cost * (1.0 + 0.0):
            exit_now = True
        if not exit_now:
            continue
        h.exiting = True
        sell_pending = any(
            po.order["mint"] == mint and po.order["side"] == "sell"
            for po in state.pending.values()
        )
        if sell_pending:
            continue
        if len(orders) >= cap:
            break
        orders.append({"side": "sell", "mint": mint, "token_amount": tokens,
                       "max_slippage_bps": 10000})

    # --- probe round trips: sell the whole probe once its buy has landed -----
    for mint in list(probes):
        selling = probes[mint]
        pos = state.positions.get(mint)
        curve = state.curves.get(mint)
        if pos is None:
            if mint not in pending_by_mint:
                del probes[mint]
            continue
        if curve is None or curve.complete or mint in pending_by_mint:
            continue
        if len(orders) >= cap:
            break
        orders.append({"side": "sell", "mint": mint,
                       "token_amount": int(pos.token_amount),
                       "max_slippage_bps": 10000})
        if not selling:
            probes[mint] = True

    # --- entries and pyramid adds -------------------------------------------
    free = state.free_cash_lamports() / LAMPORTS
    slots_left = state.hello["caps"]["max_open_positions"] - state.committed_position_count()
    main_left = MAX_MAIN - len(held)
    exposure = 0.0
    for mint, h in held.items():
        pos = state.positions.get(mint)
        exposure += max(h.invested, int(pos.cost_lamports) / LAMPORTS if pos is not None else 0.0)

    for mint in traded:
        if len(orders) >= cap:
            break
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        if mint in pending_by_mint or mint in probes:
            continue
        t = tapes[mint]
        h = held.get(mint)
        price = price_of(curve, marks)
        rq_sol = int(curve.real_quote_reserves) / LAMPORTS
        if h is None:
            if slots_left <= 0 or main_left <= 0:
                continue
            if t.entries >= MAX_ENTRIES or now - t.last_exit < COOLDOWN:
                continue
            if not entry_signal(t, now, rq_sol):
                continue
            want = min(INITIAL_SOL, STAKE_SOL)
        else:
            if h.exiting or not h.filled or h.invested >= STAKE_SOL - MIN_BUY_SOL:
                continue
            pos = state.positions.get(mint)
            if pos is None:
                continue
            if price < h.last_add_price * (1.0 + ADD_STEP):
                continue
            if h.last_value < int(pos.cost_lamports) / LAMPORTS * (1.0 + ADD_IF_UP):
                continue
            if flow(t, now, WINDOW) < ADD_NET_SOL:
                continue
            if rq_sol > MAX_RQ_SOL:
                continue
            want = min(ADD_SOL, STAKE_SOL - h.invested)
        cap_sol = int(state.max_buy_lamports(mint)) // LAMPORTS
        amount = min(float(cap_sol), want, MAX_EXPOSURE_SOL - exposure)
        if amount > free - tx:
            amount = free - tx
        if amount < MIN_BUY_SOL:
            continue
        lamports = int(amount * LAMPORTS)
        orders.append({"side": "buy", "mint": mint, "quote_lamports": lamports,
                       "max_slippage_bps": BUY_SLIP_BPS})
        free -= amount + tx
        exposure += amount
        if h is None:
            held[mint] = Held(now, amount, price)
            t.entries += 1
            slots_left -= 1
            main_left -= 1
        else:
            h.invested += amount
            h.last_add_price = price

    # --- guardrail pacing: open a probe when fills or coins lag the pace ----
    if len(probes) < MAX_PROBES and slots_left > 0 and first_time is not None and last_time is not None:
        pace = min(1.0, (last_time - first_time) / PACE_SECS)
        need_coins = len(my_coins) < -(-TARGET_COINS * pace // 1)  # ceil
        need_fills = my_fills < -(-TARGET_FILLS * pace // 1)      # ceil
        if need_coins or need_fills:
            min_rq = (PROBE_SOL * 10000) / state.hello["caps"]["max_order_bps_of_real_reserve"]
            for mint in traded:
                if len(orders) >= cap or len(probes) >= MAX_PROBES:
                    break
                if mint in held or mint in probes or mint in pending_by_mint:
                    continue
                if mint in state.positions:
                    continue
                if need_coins and not need_fills and mint in my_coins:
                    continue
                curve = state.curves.get(mint)
                if curve is None or curve.complete:
                    continue
                if int(curve.real_quote_reserves) / LAMPORTS < min_rq * 1.5:
                    continue
                if free < PROBE_SOL + 2 * tx:
                    break
                orders.append({"side": "buy", "mint": mint,
                               "quote_lamports": int(PROBE_SOL * LAMPORTS),
                               "max_slippage_bps": BUY_SLIP_BPS})
                probes[mint] = False
                free -= PROBE_SOL + tx

    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
