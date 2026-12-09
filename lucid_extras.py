"""Adds dashboard_extras['lucid'] (prop-firm accounts) to the private snapshot. Run by publish.sh before sanitizer.py.
Closed real fills only, >= DELAY_MIN old, no direction/prices/tickers/account ids (public repo).
P&L = each leg's own net_usd_research_cost (fills - $2/MNQ round-trip estimate) x contracts -- an estimate, not the
broker statement. Usage: lucid_extras.py <private_snapshot.json> <live runtime root>"""
import json, sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

DELAY_MIN = 15
ACCOUNTS = {"lucid": dict(label="50K Flex", target=3000, mll=2000), "lucid2": dict(label="150K Flex", target=9000, mll=4500)}
LEGS = {"t1": ("T1", "t1_trades.jsonl"), "mnqcont": ("T1 Cont", "mnqcont_trades.jsonl"),
        "tom": ("TOM", "tom_orders.jsonl"), "fade": ("Fade", "mnqcont_trades.jsonl")}
EXITS = {"exit_filled", "deadline_exit_filled", "flatten_filled", "partial_bracket_fill_resolved", "stop_filled"}
LOCK = 100.0   # Lucid: trailing MLL stops at starting balance + $100
# 2026-12-08 owner: show ONE account's unrealized P/L while it is in a trade (the 150K master; copies mirror it).
# Source: the copier's eval governor polls the broker's open_position_pnl every few s and writes it here (no account id).
GOV_STATUS = Path.home() / "rithmic-dev" / "data" / "governor_status.json"
OPEN_ENV, OPEN_MAX_AGE_S = "lucid2", 600


def open_pnl(now, path=GOV_STATUS):
    """(usd, as_of_utc) while in a trade, else None. A stale feed (copier down) publishes nothing rather than an old number."""
    try:
        g = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if now.timestamp() - float(g["ts"]) > OPEN_MAX_AGE_S or not float(g.get("open_pnl") or 0):
        return None
    return round(float(g["open_pnl"]), 2), datetime.fromtimestamp(g["ts"], timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def rows(path):
    try:
        return [json.loads(x) for x in path.read_text().splitlines() if x.strip()]
    except OSError:
        return []


def leg_trades(d, leg):
    try:
        qty = int(json.loads((d / "live_status.json").read_text()).get("order_qty") or 1)
    except (OSError, ValueError):
        qty = 1
    qmap = {r["session"]: int(r["qty"]) for f in d.glob("*orders.jsonl") for r in rows(f)
            if r.get("event") == "entry_submitted" and r.get("qty") and r.get("session")}   # size actually traded that day
    out = []
    for r in rows(d / LEGS[leg][1]):
        if leg == "t1":
            if r.get("mode") != "EXECUTE" or r.get("actual_gross_usd") is None:
                continue
            pnl = float(r["actual_gross_usd"]) - 2.0 * int(r.get("qty") or qmap.get(r.get("session"), qty))
        elif r.get("event") in EXITS and "net_usd_research_cost" in r:
            pnl = float(r["net_usd_research_cost"]) * qmap.get(r.get("session"), qty)
        else:
            continue
        ts = datetime.fromisoformat(str(r["exit_fill_ts"]).replace(" ", "T"))
        out.append(dict(closed_at_utc=ts.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        session=r["session"], leg=LEGS[leg][0], pnl_usd=round(pnl, 2)))
    return out


def build(root, now, gov_status=GOV_STATUS):
    cutoff = (now - timedelta(minutes=DELAY_MIN)).strftime("%Y-%m-%dT%H:%M:%SZ")
    accounts, op = [], open_pnl(now, gov_status)
    for env, a in ACCOUNTS.items():
        tr = sorted((t for leg in LEGS for t in leg_trades(root / f"runtime_{leg}_{env}", leg) if t["closed_at_utc"] <= cutoff),
                    key=lambda t: t["closed_at_utc"])
        daily = {}
        for t in tr:
            daily[t["session"]] = daily.get(t["session"], 0.0) + t["pnl_usd"]
        bal = peak = 0.0
        for s in sorted(daily):                       # EOD trailing drawdown
            bal += daily[s]; peak = max(peak, bal)
        floor = min(peak - a["mll"], LOCK)
        status = [json.loads(p.read_text()) for p in root.glob(f"runtime_*_{env}/live_status.json")]
        accounts.append(dict(account=a["label"], pnl_usd=round(bal, 2), target_usd=a["target"], to_target_usd=round(a["target"] - bal, 2),
                             cushion_usd=round(bal - floor, 2), mll_usd=a["mll"], trades=len(tr),
                             legs_running=sum(s.get("mode") == "EXECUTE" for s in status), legs_total=len(LEGS),
                             daily=[dict(session=s, pnl_usd=round(v, 2)) for s, v in sorted(daily.items())],
                             latest_trades=[dict(t, account=a["label"]) for t in tr[-25:]],
                             open_pnl_usd=op[0] if op and env == OPEN_ENV else None,
                             open_pnl_as_of_utc=op[1] if op and env == OPEN_ENV else None))
    return dict(updated_at_utc=now.strftime("%Y-%m-%dT%H:%M:%SZ"), delay_minutes=DELAY_MIN, accounts=accounts)


if __name__ == "__main__":
    snap_path, root = Path(sys.argv[1]), Path(sys.argv[2])
    snap = json.loads(snap_path.read_text())
    snap.setdefault("dashboard_extras", {})["lucid"] = build(root, datetime.now(timezone.utc))
    snap_path.write_text(json.dumps(snap))
