"""Paper trader for QuantDesk's Noise Band on MNQ. Standard library only, paper money only.

Rules (the same as QuantDesk's noiseband.py), regular session, 5-minute bars, New York time:
  - band = standard deviation of (close - 9:30 open) at that time of day over the prior 14 sessions (needs 10)
  - BUY / SELL when a bar closes more than TRIGGER x band above / below the 9:30 open, until the 14:30 bar;
    filled at the next bar's open
  - trailing stop 3 x band, checked on 5-minute closes; flat at the last bar of the session; one trade a day

It follows two triggers side by side, 1 x (on test) and 2 x (the original), 1 contract each, after
$0.74 round-trip fees and 1 tick of slippage each way.

The rules only use closed bars, so a session can be replayed exactly after it ends. That makes the record
independent of how late GitHub runs this. Only sessions that open AFTER the paper test started are
recorded, each one once, and a recorded session is never changed.

    python bot/noise_paper.py            # one run (used by GitHub Actions)
"""
import json
import os
import statistics
import sys
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ET = ZoneInfo("America/New_York")
OPEN, CLOSE, LAST_SIGNAL = 570, 960, 870      # minutes after midnight; a signal bar must END by 14:30
LOOKBACK, NEED, TRAIL = 14, 10, 3.0
TRIGGERS = {"1x": 1.0, "2x": 2.0}
POINT, COST = 2.0, 0.74 + 2 * 0.25 * 2.0      # $ per point; fees plus 1 tick each way
MIN_BARS = 36                                 # fewer 5-minute bars than this is a broken download, not a half day


def sessions(bars):
    """[{t, o, h, l, c}] with t = bar start -> {date: {minute: bar}} for sessions that have their 9:30 bar."""
    days = {}
    for b in bars:
        et = datetime.fromtimestamp(b["t"], ET)
        m = et.hour * 60 + et.minute
        if et.weekday() < 5 and OPEN <= m < CLOSE and m % 5 == 0:
            days.setdefault(et.date().isoformat(), {})[m] = b
    return {d: v for d, v in sorted(days.items()) if OPEN in v}


def bands(prior):
    """Band per minute of day from earlier sessions, oldest first."""
    out = {}
    for m in range(OPEN, CLOSE, 5):
        devs = [s[m]["c"] - s[OPEN]["o"] for s in prior[-LOOKBACK:] if m in s]
        if len(devs) >= NEED:
            out[m] = statistics.stdev(devs)
    return out


def replay(day, band, k):
    """One finished session -> the trade, or None."""
    mins = sorted(day)
    base = day[OPEN]["o"]
    pos = 0
    pending = trade = None
    stop = 0.0
    for i, m in enumerate(mins):
        b, w = day[m], band.get(m)
        if pending:
            pos, width = pending
            pending = None
            stop = b["o"] - pos * TRAIL * width
            trade = {"side": "BUY" if pos > 0 else "SELL", "entry_t": b["t"], "entry": b["o"], "stop": round(stop, 2)}
        if pos:
            hit = False
            if w is not None:
                stop = max(stop, b["c"] - TRAIL * w) if pos > 0 else min(stop, b["c"] + TRAIL * w)
                hit = (b["c"] - stop) * pos <= 0
            if hit or i == len(mins) - 1:
                pts = (b["c"] - trade["entry"]) * pos
                trade.update(exit_t=b["t"] + 300, exit=b["c"], reason="stop" if hit else "close",
                             pts=round(pts, 2), pnl=round(pts * POINT - COST, 2))
                return trade
            continue
        if trade is None and w is not None and m + 5 <= LAST_SIGNAL and i < len(mins) - 1:
            side = 1 if b["c"] > base + k * w else -1 if b["c"] < base - k * w else 0
            if side:
                pending = (side, w)
    return None


def finished(date, day, now):
    """True once the session can't change any more. The feed runs about 10 minutes late, so allow 30."""
    et = datetime.fromtimestamp(now, ET)
    if date < et.date().isoformat():
        return True
    return date == et.date().isoformat() and et.hour * 60 + et.minute >= CLOSE + 30 and CLOSE - 5 in day


def session_open(date):
    y, m, d = map(int, date.split("-"))
    return datetime(y, m, d, 9, 30, tzinfo=ET).timestamp()


def summary(days, key):
    pnl = [d[key]["pnl"] for d in days if d.get(key)]
    eq = peak = dd = 0.0
    for p in pnl:
        eq += p
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    return {"trades": len(pnl), "wins": sum(p > 0 for p in pnl), "net": round(eq, 2), "max_drawdown": round(dd, 2),
            "avg": round(eq / len(pnl), 2) if pnl else None, "worst": min(pnl) if pnl else None}


def update(state, bars, now):
    """Record every finished session that opened after the test started and isn't recorded yet."""
    state = state or {"started": int(now), "days": []}
    days = sessions(bars)
    have = {d["date"] for d in state["days"]}
    names = list(days)
    for i, date in enumerate(names):
        if date in have or session_open(date) <= state["started"] or not finished(date, days[date], now):
            continue
        good = [days[n] for n in names[:i] if len(days[n]) >= MIN_BARS]
        band = bands(good)
        row = {"date": date, "bars": len(days[date])}
        if len(days[date]) < MIN_BARS or not band:
            row["skipped"] = "not enough price data"
        else:
            row.update({key: replay(days[date], band, k) for key, k in TRIGGERS.items()})
        state["days"].append(row)
    state["days"].sort(key=lambda d: d["date"])
    state["summary"] = {key: summary(state["days"], key) for key in TRIGGERS}
    state["last_bar_t"] = bars[-1]["t"] if bars else None
    return state


def money(x):
    return "n/a" if x is None else f"{'-' if x < 0 else '+'}${abs(x):,.0f}"


def markdown(state):
    start = datetime.fromtimestamp(state["started"], ET)
    out = ["# Noise Band paper test", "",
           f"Started {start:%Y-%m-%d %H:%M} New York time. Paper money, 1 MNQ, after fees and slippage. Updated after each session.", "",
           "| Trigger | Trades | Wins | Net | Average | Worst trade | Max drawdown |", "|---|---|---|---|---|---|---|"]
    for key, name in (("1x", "**1× (on test)**"), ("2x", "2× (original)")):
        s = state["summary"][key]
        out.append(f"| {name} | {s['trades']} | {s['wins']} | {money(s['net'])} | {money(s['avg'])} | {money(s['worst'])} | ${s['max_drawdown']:,.0f} |")
    out += ["", "For comparison, the 2021 to 2026 backtest averaged +$30 a trade at 1× and +$34 at 2×, with a worst drawdown of $5,043 at 1×. "
            "Results swing a lot from trade to trade, so a few weeks can show the test is broken but can't prove an edge.", "",
            "| Session | 1× | 2× |", "|---|---|---|"]

    def cell(t):
        return "no trade" if not t else f"{t['side']} {t['entry']:,.2f} → {t['exit']:,.2f} ({t['reason']}) {money(t['pnl'])}"
    for d in reversed(state["days"]):
        out.append(f"| {d['date']} | {d['skipped']} | |" if d.get("skipped") else f"| {d['date']} | {cell(d['1x'])} | {cell(d['2x'])} |")
    if not state["days"]:
        out.append("| Waiting for the first session to finish | | |")
    return "\n".join(out + ["", "Not financial advice.", ""])


def main():
    import cloud_bot                          # same Yahoo download as the other bot
    path = os.environ.get("NOISE_STATE", os.path.join(ROOT, "state", "noise-paper.json"))
    state = None
    if os.path.exists(path):                  # an unreadable record must stop the run, never restart the test
        with open(path) as f:
            state = json.load(f)
    bars, _ = cloud_bot.fetch_bars("MNQ=F", "5m")
    now = time.time()
    bars = [b for b in bars if b["t"] + 300 <= now]
    before = json.dumps(state, sort_keys=True)
    state = update(state, bars, now)
    if len(sessions(bars)) < NEED + 1:
        print("warning: only", len(sessions(bars)), "sessions downloaded")
    cloud_bot.save_state(path, state)
    with open(os.path.splitext(path)[0] + ".md", "w", encoding="utf-8") as f:
        f.write(markdown(state))
    print("changed" if json.dumps(state, sort_keys=True) != before else "no change", state["summary"],
          "last bar", datetime.fromtimestamp(state["last_bar_t"], timezone.utc).isoformat() if state["last_bar_t"] else None)


if __name__ == "__main__":
    main()
