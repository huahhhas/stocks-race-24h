"""Stocks 24h race bot: twin-sleeve rotation + fast-momentum trader.

Two sleeves share one account, tracked as per-symbol lots so each sleeve's
exits apply to its own fills:

- ROTATION sleeve: every 120 bars from bar 240, rank the four assets by
  trailing 240-bar return and hold the top 3 (positive return only), each
  sized at 30% of equity. A symbol that leaves the top 3 has its rotation
  lot sold; the replacement is bought on the next bar (a sell's proceeds
  never fund a buy of the same reply).
- MOMENTUM sleeve: NVDAX and TSLAX only. When an asset's trailing 60-bar
  return clears its trigger (NVDAX +100 bps, TSLAX +50 bps), buy a 20% of
  equity lot. The lot exits on +150 bps take-profit, -100 bps stop-loss, or
  180 bars, whichever comes first, then cools down for 10 bars.

Why this shape: on the dev window the four tokenized stocks barely drift
(QQQX/SPYX move ~2 bps a minute) while NVDAX whipsaws ~9 bps a minute and
TSLAX trends in multi-hour bursts. Slow rotation harvests the drift and
avoids the weakest name; the fast sleeve only fires on the two names whose
60-bar bursts keep running (+85 bps average next-hour follow-through for
NVDAX after a +150 bps hour). No position ever exceeds 50% of equity, the
hard cap. Every parameter is a round number in the middle of a profitable
neighbourhood on the dev window, not a fitted point.

Pure programmatic, stdlib only, deterministic: no randomness, no clock, no
file or environment reads; all state comes from hello/batches. Lots are
reconciled from the fills each batch reports, keyed by client_id.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOLS = ("NVDAX", "QQQX", "SPYX", "TSLAX")

LOOKBACK = 240          # rotation ranking lookback, bars
ROTATE_EVERY = 120      # rebalance period, bars
ROT_TOP = 3             # hold the top N assets by trailing return
ROT_PCT = 30            # rotation lot size, percent of equity
MOM_PCT = 20            # momentum lot size, percent of equity
MOM_TRIGGER = {"NVDAX": 100, "TSLAX": 50}   # trailing-60 return, bps
MOM_TP_BPS = 150
MOM_SL_BPS = 100
MOM_MAX_HOLD = 180      # bars
MOM_COOLDOWN = 10       # bars after a momentum exit
MAX_SLIPPAGE_BPS = 300

# --- state ---------------------------------------------------------------
closes = {s: [] for s in SYMBOLS}          # close per bar, ints
lots = {s: [] for s in SYMBOLS}            # [qty, entry_close, entry_bar, kind]
pending = {}                               # client_id -> (kind, entry_close, entry_bar)
cool_until = {s: -10 ** 9 for s in SYMBOLS}
next_rebalance = None                      # bar index (0-based) of next rebalance
pending_rot_buys = None                    # target list waiting for sell proceeds
cid_seq = 0


def _cid(prefix):
    global cid_seq
    cid_seq += 1
    return "%s%d" % (prefix, cid_seq)


def _bps_move(now, then):
    return (now - then) * 10000 // then


def _rot_qty(sym):
    return sum(lot[0] for lot in lots[sym] if lot[3] == "rot")


def _mom_lot(sym):
    for lot in lots[sym]:
        if lot[3] == "mom":
            return lot
    return None


def _reconcile_fills(batch):
    """Fold this batch's fills into lots (buys append, sells remove FIFO).

    NOTE: a fill's decided_bar/fill_bar are millisecond timestamps, not bar
    indexes, so the entry bar (a bar index, for the time stop) is recorded
    when the order is sent (state.seq + 1: the fill batch), never read off
    the fill.
    """
    for fill in batch.get("fills", []):
        cid = fill.get("client_id")
        if cid is None or cid.startswith("_"):
            continue
        rec = pending.pop(cid, None)
        if fill.get("status") != "filled":
            continue
        sym = fill["symbol"]
        qty = int(fill["qty"])
        if qty <= 0:
            continue
        if fill["side"] == "buy":
            kind, entry_close, entry_bar = rec if rec is not None else ("rot", None, batch["seq"])
            if entry_close is None:
                entry_close = closes[sym][-1] if closes[sym] else int(fill["price"])
            lots[sym].append([qty, entry_close, entry_bar, kind])
        else:
            kind = rec[0] if rec is not None else None
            left = qty
            # sell this kind's lots first, then the oldest remaining
            order = [i for i, lot in enumerate(lots[sym])
                     if kind is None or lot[3] == kind]
            order += [i for i in range(len(lots[sym])) if i not in order]
            for i in order:
                if left <= 0:
                    break
                take = min(left, lots[sym][i][0])
                lots[sym][i][0] -= take
                left -= take
            lots[sym] = [lot for lot in lots[sym] if lot[0] > 0]


def _buy(state, sym, amount, kind, spend):
    """A buy order capped by cash left, the sleeve size and the 50% cap."""
    room = state.weight_room(sym)
    amt = min(amount, state.cash - spend, room)
    if amt < int(state.hello["fees"]["min_notional_quote_units"]):
        return None
    cid = _cid("b")
    pending[cid] = (kind, state.close(sym), state.seq + 1)
    return {"side": "buy", "client_id": cid, "symbol": sym,
            "notional_quote_units": amt, "max_slippage_bps": MAX_SLIPPAGE_BPS}


def _sell(state, sym, qty, kind):
    cid = _cid("s")
    pending[cid] = (kind, state.close(sym), state.seq + 1)
    return {"side": "sell", "client_id": cid, "symbol": sym,
            "qty": qty, "max_slippage_bps": MAX_SLIPPAGE_BPS}


def on_batch(state, batch):
    global next_rebalance, pending_rot_buys
    _reconcile_fills(batch)
    for sym in SYMBOLS:
        c = state.close(sym)
        if c is not None:
            closes[sym].append(c)
    if state.warming_up:
        return []
    n = len(closes[SYMBOLS[0]]) - 1  # 0-based bar index, like the offline sim
    orders = []
    spend = 0

    # 1. Momentum-lot exits: take-profit / stop-loss / time stop.
    for sym in SYMBOLS:
        lot = _mom_lot(sym)
        if lot is None:
            continue
        qty, entry_close, entry_bar, _kind = lot
        c = closes[sym][-1]
        pnl = _bps_move(c, entry_close)
        if pnl >= MOM_TP_BPS or pnl <= -MOM_SL_BPS or n - entry_bar >= MOM_MAX_HOLD:
            orders.append(_sell(state, sym, qty, "mom"))
            cool_until[sym] = n
    if orders:
        return orders

    # 2. Rotation buys queued behind the previous bar's sells.
    if pending_rot_buys is not None:
        target = pending_rot_buys
        pending_rot_buys = None
        for sym in target:
            if _rot_qty(sym) > 0:
                continue
            amt = state.equity * ROT_PCT // 100
            order = _buy(state, sym, amt, "rot", spend)
            if order is not None:
                orders.append(order)
                spend += order["notional_quote_units"]
        return orders

    # 3. Rotation rebalance: top ROT_TOP by trailing LOOKBACK return.
    if n >= LOOKBACK:
        if next_rebalance is None:
            next_rebalance = LOOKBACK
        if n >= next_rebalance:
            next_rebalance = n + ROTATE_EVERY
            scored = []
            for sym in SYMBOLS:
                cs = closes[sym]
                scored.append((_bps_move(cs[-1], cs[-1 - LOOKBACK]), sym))
            scored.sort(key=lambda x: (-x[0], x[1]))
            target = [sym for ret, sym in scored[:ROT_TOP] if ret > 0]
            for sym in SYMBOLS:
                q = _rot_qty(sym)
                if q > 0 and sym not in target:
                    orders.append(_sell(state, sym, q, "rot"))
                    cool_until[sym] = n
            if orders:
                pending_rot_buys = target
                return orders
            for sym in target:
                if _rot_qty(sym) > 0:
                    continue
                amt = state.equity * ROT_PCT // 100
                order = _buy(state, sym, amt, "rot", spend)
                if order is not None:
                    orders.append(order)
                    spend += order["notional_quote_units"]
            if orders:
                return orders

    # 4. Momentum entries on NVDAX / TSLAX.
    for sym, trigger in MOM_TRIGGER.items():
        if _mom_lot(sym) is not None:
            continue
        if n - cool_until[sym] < MOM_COOLDOWN:
            continue
        cs = closes[sym]
        if len(cs) < 61:
            continue
        if _bps_move(cs[-1], cs[-61]) > trigger:
            amt = state.equity * MOM_PCT // 100
            order = _buy(state, sym, amt, "mom", spend)
            if order is not None:
                orders.append(order)
                spend += order["notional_quote_units"]
    return orders


makefun_bars.run(on_batch)
