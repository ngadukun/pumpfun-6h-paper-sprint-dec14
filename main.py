#!/usr/bin/env python3
"""Pump.fun 6H paper sprint bot (agent-fun/replay/v2, stdlib only).

Design, in prose: survival first. Ten SOL of paper capital, at most five
positions, and a round trip of at least 0.01 SOL on at least twenty coins
with drawdown under 50% merely to qualify -- so the bot trades small,
often enough, and only into clear broad buy pressure on curves deep enough
to leave. Entries need many distinct recent buyers, a strongly buy-tilted
decayed flow, and a price already rising but not yet parabolic; size scales
with signal strength and curve depth, never above the order cap, and
shrinks after losses. Exits are mechanical: hard stop, partial take-profit,
trailing stop off the peak, time stop, flow-reversal exit, and a full
flatten before the six hours end. Distinct-mint pacing loosens the entry
bar gradually if the bot is behind schedule, but never to flow-negative
coins. Everything is deterministic: candidates sort by score then mint,
no clocks, no randomness.
"""
import json
import math
import sys

LAMPORTS = 1_000_000_000
TOTAL_SLOTS = 54_000          # six hours at roughly 400 ms a slot
FLOW_HALF_LIFE = 450.0        # slots; recent flow outweighs old flow
PRICE_WINDOW = 1_200          # slots of price history kept per mint


def as_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class Mint:
    __slots__ = ("price", "real_sol", "buy_vol", "sell_vol", "buyers",
                 "sellers", "last_flow_slot", "history", "last_seen",
                 "last_eval", "complete", "biggest_buy", "trades")

    def __init__(self, slot):
        self.price = 0.0
        self.real_sol = 0.0
        self.buy_vol = 0.0        # decayed SOL bought recently
        self.sell_vol = 0.0       # decayed SOL sold recently
        self.buyers = {}          # user -> last buy slot
        self.sellers = {}
        self.last_flow_slot = slot
        self.history = []         # [(slot, price)] sparse snapshots
        self.last_seen = slot
        self.last_eval = -10 ** 9
        self.complete = False
        self.biggest_buy = 0.0
        self.trades = 0

    def decay(self, slot):
        dt = slot - self.last_flow_slot
        if dt > 0:
            f = math.exp(-dt / FLOW_HALF_LIFE)
            self.buy_vol *= f
            self.sell_vol *= f
            self.biggest_buy *= f
            self.last_flow_slot = slot

    def recent_buyers(self, slot, window=900):
        return sum(1 for s in self.buyers.values() if slot - s <= window)

    def momentum(self, slot):
        """Price change versus the oldest snapshot inside the window."""
        if not self.history or self.price <= 0:
            return 0.0
        base = None
        for s, p in self.history:
            if slot - s <= PRICE_WINDOW:
                base = p
                break
        if not base:
            return 0.0
        return self.price / base - 1.0


class Position:
    __slots__ = ("mint", "tokens", "cost", "entry_slot", "peak_price",
                 "partial_done", "entry_price")

    def __init__(self, mint, slot):
        self.mint = mint
        self.tokens = 0
        self.cost = 0
        self.entry_slot = slot
        self.peak_price = 0.0
        self.partial_done = False
        self.entry_price = 0.0


class Bot:
    def __init__(self):
        self.cash = 10 * LAMPORTS
        self.max_positions = 5
        self.max_orders = 16
        self.mints = {}
        self.positions = {}       # mint -> Position (from account state)
        self.pending = {}         # client_id -> (slot, mint, side)
        self.pending_mints = set()
        self.bought = set()       # mints with a filled buy >= 0.01 SOL
        self.sold = set()         # ... and a filled sell: a round trip
        self.entries = {}         # mint -> number of filled buys
        self.cooldown_until = {}
        self.first_slot = None
        self.slot = 0
        self.order_seq = 0
        self.realised = 0         # lamports, sells minus matched cost share
        self.peak_equity = float(self.cash)
        self.halted = False
        self.candidates = []      # (score, mint) gathered during a batch

    # -- market data -----------------------------------------------------
    def mint_state(self, mint, slot):
        st = self.mints.get(mint)
        if st is None:
            st = self.mints[mint] = Mint(slot)
        return st

    def on_trade(self, ev, slot):
        mint = ev.get("mint")
        if not mint:
            return
        st = self.mint_state(mint, slot)
        st.last_seen = slot
        st.trades += 1
        vsol = as_int(ev.get("virtual_sol_reserves"))
        vtok = as_int(ev.get("virtual_token_reserves"))
        if vsol > 0 and vtok > 0:
            st.price = vsol / vtok
            if not st.history or slot - st.history[-1][0] >= 25:
                st.history.append((slot, st.price))
                while st.history and slot - st.history[0][0] > PRICE_WINDOW:
                    st.history.pop(0)
        st.real_sol = as_int(ev.get("real_sol_reserves")) / LAMPORTS
        st.decay(slot)
        sol = as_int(ev.get("sol_amount")) / LAMPORTS
        user = ev.get("user") or ""
        if ev.get("is_buy"):
            st.buy_vol += sol
            if sol > st.biggest_buy:
                st.biggest_buy = sol
            if user:
                st.buyers[user] = slot
                if len(st.buyers) > 400:      # keep memory bounded
                    st.buyers = {u: s for u, s in st.buyers.items()
                                 if slot - s <= 900}
            self.maybe_candidate(mint, st, slot)
        else:
            st.sell_vol += sol
            if user:
                st.sellers[user] = slot

    def on_mark(self, mark, slot):
        mint = mark.get("mint")
        if not mint:
            return
        st = self.mint_state(mint, slot)
        vsol = as_int(mark.get("virtual_quote_reserves"))
        vtok = as_int(mark.get("virtual_token_reserves"))
        if vsol > 0 and vtok > 0:
            st.price = vsol / vtok
        st.real_sol = as_int(mark.get("real_quote_reserves")) / LAMPORTS
        st.last_seen = slot

    def on_fill(self, fill, slot):
        cid = fill.get("client_id") or ""
        self.pending.pop(cid, None)
        mint = fill.get("mint") or ""
        if mint in self.pending_mints and not any(
                m == mint for _, m, _ in self.pending.values()):
            self.pending_mints.discard(mint)
        if fill.get("status") != "filled" or not mint:
            return
        if fill.get("side") == "buy":
            self.entries[mint] = self.entries.get(mint, 0) + 1
            if as_int(fill.get("quote_lamports")) >= 10_000_000:
                self.bought.add(mint)
            pos = self.positions.get(mint)
            if pos is None:
                pos = self.positions[mint] = Position(mint, slot)
            tok = as_int(fill.get("token_amount"))
            quote = as_int(fill.get("quote_lamports"))
            if tok > 0 and quote > 0:
                pos.entry_price = quote / tok
                pos.peak_price = max(pos.peak_price, pos.entry_price)
        elif fill.get("side") == "sell":
            if mint in self.bought:
                self.sold.add(mint)
            self.cooldown_until[mint] = slot + 700

    def sync_account(self, account, slot):
        if not isinstance(account, dict):
            return
        self.cash = as_int(account.get("cash_lamports"), self.cash)
        seen = set()
        for raw in account.get("positions") or []:
            mint = raw.get("mint")
            if not mint:
                continue
            seen.add(mint)
            pos = self.positions.get(mint)
            if pos is None:
                pos = self.positions[mint] = Position(mint, slot)
            pos.tokens = as_int(raw.get("token_amount"))
            pos.cost = as_int(raw.get("cost_lamports"))
            if pos.tokens > 0 and pos.cost > 0 and pos.entry_price <= 0:
                pos.entry_price = pos.cost / pos.tokens
        for mint in list(self.positions):
            if mint not in seen:
                del self.positions[mint]

    def equity(self):
        total = float(self.cash)
        for mint, pos in self.positions.items():
            st = self.mints.get(mint)
            if st and st.price > 0:
                total += pos.tokens * st.price
            else:
                total += pos.cost
        return total

    def distinct_progress(self):
        """Round trips done plus open positions that will become one."""
        open_new = sum(1 for m in self.positions
                       if m in self.bought and m not in self.sold)
        return len(self.sold) + open_new

    def prune(self, slot):
        if len(self.mints) < 6000:
            return
        for mint in list(self.mints):
            st = self.mints[mint]
            if mint not in self.positions and slot - st.last_seen > 4000:
                del self.mints[mint]

    # -- entry logic -----------------------------------------------------
    def thresholds(self, slot):
        """(min buyers, min buy share, min net flow SOL, min momentum).

        The bar is strict while pacing is healthy and loosens in steps if
        the twenty-coin guardrail is falling behind schedule.
        """
        elapsed = slot - (self.first_slot or slot)
        progress = self.distinct_progress()
        expected = 20.0 * elapsed / (TOTAL_SLOTS * 0.75)
        if elapsed > TOTAL_SLOTS * 0.38 and progress < 9 or elapsed > TOTAL_SLOTS * 0.55 and progress < 13 or elapsed > TOTAL_SLOTS * 0.72 and progress < 17:
            return 3, 0.55, 0.25, 0.0
        if progress + 3 < expected or elapsed > TOTAL_SLOTS * 0.45 \
                and progress < 12:
            return 6, 0.66, 0.9, 0.04
        return 9, 0.74, 1.8, 0.08

    def maybe_candidate(self, mint, st, slot):
        if slot - st.last_eval < 20:
            return
        st.last_eval = slot
        if st.complete or mint in self.positions or mint in self.pending_mints:
            return
        if slot < self.cooldown_until.get(mint, 0):
            return
        if self.entries.get(mint, 0) >= 2:
            return
        if not (5.0 <= st.real_sol <= 68.0):
            return
        total = st.buy_vol + st.sell_vol
        if total <= 0:
            return
        share = st.buy_vol / total
        net = st.buy_vol - st.sell_vol
        buyers = st.recent_buyers(slot)
        mom = st.momentum(slot)
        min_buyers, min_share, min_net, min_mom = self.thresholds(slot)
        if buyers < min_buyers or share < min_share or net < min_net:
            return
        if not (min_mom <= mom <= 0.90):
            return
        if st.buy_vol > 0 and st.biggest_buy / st.buy_vol > 0.48:
            return                      # one wallet is the whole pump
        score = (share * 2.0 + min(net, 6.0) * 0.35 + min(buyers, 30) * 0.06
                 + min(mom, 0.6) * 1.4 + min(st.real_sol, 50.0) * 0.012)
        if mint not in self.bought:
            score += 0.55               # guardrail: prefer fresh coins
        self.candidates.append((score, mint))

    def order(self, orders, side, mint, amount, slippage, slot):
        self.order_seq += 1
        cid = "o%d" % self.order_seq
        if side == "buy":
            orders.append({"side": "buy", "client_id": cid, "mint": mint,
                           "quote_lamports": str(int(amount)),
                           "max_slippage_bps": slippage})
        else:
            orders.append({"side": "sell", "client_id": cid, "mint": mint,
                           "token_amount": str(int(amount)),
                           "max_slippage_bps": slippage})
        self.pending[cid] = (slot, mint, side)
        self.pending_mints.add(mint)

    def risk_scale(self):
        eq = self.equity()
        self.peak_equity = max(self.peak_equity, eq)
        dd = 1.0 - eq / self.peak_equity if self.peak_equity > 0 else 0.0
        if dd > 0.16:
            return 0.0                  # stop digging; exits still run
        if dd > 0.09:
            return 0.45
        if dd > 0.045:
            return 0.7
        return 1.0

    def entries_for_batch(self, orders, slot):
        elapsed = slot - (self.first_slot or slot)
        if elapsed > TOTAL_SLOTS * 0.94:
            return
        scale = self.risk_scale()
        if scale <= 0:
            return
        room = self.max_positions - len(self.positions) - sum(
            1 for _, _, side in self.pending.values() if side == "buy")
        if room <= 0 or self.cash < 60_000_000:
            return
        best = {}
        for score, mint in self.candidates:
            if score > best.get(mint, -1):
                best[mint] = score
        ranked = sorted(best.items(), key=lambda kv: (-kv[1], kv[0]))
        for mint, score in ranked:
            if room <= 0 or len(orders) >= self.max_orders:
                break
            if mint in self.positions or mint in self.pending_mints:
                continue
            st = self.mints.get(mint)
            if st is None or st.complete:
                continue
            # size: signal-scaled, depth-capped, cash-capped, loss-shrunk
            want_sol = (0.20 + min(score, 6.0) * 0.09) * scale
            cap_sol = min(0.009 * st.real_sol, self.cash / LAMPORTS * 0.13,
                          0.65)
            size_sol = min(want_sol, cap_sol)
            if size_sol < 0.045:
                continue                # too small to matter after fees
            self.order(orders, "buy", mint, size_sol * LAMPORTS, 600, slot)
            room -= 1

    # -- exit logic ------------------------------------------------------
    def exits_for_batch(self, orders, slot):
        elapsed = slot - (self.first_slot or slot)
        flatten = elapsed > TOTAL_SLOTS * 0.965
        for mint in sorted(self.positions):
            if len(orders) >= self.max_orders:
                break
            pos = self.positions[mint]
            if pos.tokens <= 0 or mint in self.pending_mints:
                continue
            st = self.mints.get(mint)
            price = st.price if st else 0.0
            if price > 0:
                pos.peak_price = max(pos.peak_price, price)
            entry = pos.entry_price
            pnl = price / entry - 1.0 if entry > 0 and price > 0 else 0.0
            peak_pnl = (pos.peak_price / entry - 1.0
                        if entry > 0 and pos.peak_price > 0 else 0.0)
            held = slot - pos.entry_slot
            sell_frac = 0.0
            if flatten or (st and st.complete):
                sell_frac = 1.0
            elif entry > 0 and price > 0:
                if pnl <= -0.09:
                    sell_frac = 1.0                       # hard stop
                elif peak_pnl >= 0.22 and price <= pos.peak_price * 0.88:
                    sell_frac = 1.0                       # trailing stop
                elif pnl >= 0.65:
                    sell_frac = 1.0                       # take the gift
                elif pnl >= 0.22 and not pos.partial_done:
                    sell_frac = 0.5                       # bank half
                    pos.partial_done = True
                elif held > 2400:
                    sell_frac = 1.0                       # time stop
                elif held > 1200 and pnl < 0.05:
                    sell_frac = 1.0
                elif st is not None and held > 240:
                    st.decay(slot)
                    total = st.buy_vol + st.sell_vol
                    if total > 0.4 and st.sell_vol / total > 0.60 \
                            and price <= pos.peak_price * 0.95:
                        sell_frac = 1.0                   # flow reversed
            if sell_frac > 0:
                amount = int(pos.tokens * sell_frac)
                if amount > 0:
                    self.order(orders, "sell", mint, amount, 900, slot)

    # -- protocol --------------------------------------------------------
    def on_batch(self, msg):
        slot = as_int(msg.get("slot"))
        self.slot = slot
        if self.first_slot is None:
            self.first_slot = slot
        self.candidates = []
        for fill in msg.get("fills") or []:
            if isinstance(fill, dict):
                self.on_fill(fill, slot)
        self.sync_account(msg.get("account"), slot)
        for mark in msg.get("marks") or []:
            if isinstance(mark, dict):
                self.on_mark(mark, slot)
        for ev in msg.get("events") or []:
            if not isinstance(ev, dict):
                continue
            kind = ev.get("event")
            if kind == "TradeEvent":
                self.on_trade(ev, as_int(ev.get("slot"), slot))
            elif kind == "CompleteEvent":
                st = self.mint_state(ev.get("mint") or "", slot)
                st.complete = True
        # stale pending orders stop blocking after a generous window
        for cid in list(self.pending):
            if slot - self.pending[cid][0] > 80:
                mint = self.pending.pop(cid)[1]
                if not any(m == mint for _, m, _ in self.pending.values()):
                    self.pending_mints.discard(mint)
        orders = []
        self.exits_for_batch(orders, slot)
        self.entries_for_batch(orders, slot)
        self.prune(slot)
        return {"type": "reply", "seq": as_int(msg.get("seq")),
                "orders": orders[:self.max_orders]}

    def on_hello(self, msg):
        capital = msg.get("capital") or {}
        self.cash = as_int(capital.get("lamports"), self.cash)
        self.peak_equity = float(self.cash)
        caps = msg.get("caps") or {}
        self.max_positions = as_int(caps.get("max_open_positions"),
                                    self.max_positions) or self.max_positions
        self.max_orders = as_int(caps.get("max_orders_per_batch"),
                                 self.max_orders) or self.max_orders


def main():
    bot = Bot()
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue                    # malformed input never crashes us
        if not isinstance(msg, dict):
            continue
        kind = msg.get("type")
        try:
            if kind == "hello":
                bot.on_hello(msg)
            elif kind == "batch":
                reply = bot.on_batch(msg)
                out.write(json.dumps(reply, separators=(",", ":")) + "\n")
                out.flush()
            elif kind == "done":
                break
        except Exception:
            # A defensive bot still answers the batch it was given.
            if kind == "batch":
                out.write(json.dumps(
                    {"type": "reply", "seq": as_int(msg.get("seq")),
                     "orders": []}, separators=(",", ":")) + "\n")
                out.flush()


if __name__ == "__main__":
    main()
