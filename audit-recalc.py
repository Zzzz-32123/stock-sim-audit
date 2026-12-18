#!/usr/bin/env python3
"""Read original daily archives and independently recompute ledger checks."""
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
import json
from pathlib import Path
import sys

CENT = Decimal("0.01")
GOAL = Path(__file__).resolve().parent / "data"


def yuan(value):
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


def load_day(root, day):
    raw = json.loads((root / f"股市模拟-{day}.json").read_text(), parse_float=Decimal)
    return raw.get("data", raw)


def compute(buy, mark, shares):
    buy_amount, sell_amount = buy * shares, mark * shares
    breakdown = {
        "buyCommission": yuan(max(5, buy_amount * Decimal(".00025"))),
        "buyTransfer": yuan(buy_amount * Decimal(".00001")),
        "sellCommission": yuan(max(5, sell_amount * Decimal(".00025"))),
        "sellTransfer": yuan(sell_amount * Decimal(".00001")),
        "sellStampDuty": yuan(sell_amount * Decimal(".0005")),
    }
    breakdown["buyTotal"] = breakdown["buyCommission"] + breakdown["buyTransfer"]
    breakdown["sellTotal"] = sum(breakdown[key] for key in ("sellCommission", "sellTransfer", "sellStampDuty"))
    breakdown["total"] = breakdown["buyTotal"] + breakdown["sellTotal"]
    gross = yuan(sell_amount - buy_amount)
    net = gross - breakdown["total"]
    points = shares * ((net > 0) - (net < 0))
    return breakdown, gross, net, points


def trading_gap(start, end):
    day, end_day = date.fromisoformat(start), date.fromisoformat(end)
    count = 0
    while day < end_day:
        day += timedelta(days=1)
        count += day.weekday() < 5
    return count


def scores(rows, partner):
    totals = dict.fromkeys(("muse", "gpt", "deepseek"), 0)
    for row, points in rows:
        owners = ("muse", partner) if row["player"] == "joint" else (row["player"],)
        for owner in owners:
            totals[owner] += points
    return totals


def print_row(day, row, mark, basis, plan_gap="-"):
    fees, gross, net, points = compute(Decimal(row["baselinePrice"]), Decimal(mark), row["shares"])
    fields = [
        day, row.get("id", "-"), row["symbol"], row["name"], row["player"],
        row["shares"], row["baselinePrice"], mark, gross, fees["buyTotal"],
        fees["sellTotal"], fees["sellStampDuty"], fees["total"], net, points,
        row.get("plannedSellDate", "-"), plan_gap, basis,
    ]
    print("\t".join(map(str, fields)))
    return fees, gross, net, points


def main():
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else GOAL
    days = ["2026-12-15", "2026-12-16", "2026-12-17"]
    pre, old, new = (load_day(root, day) for day in days)
    print("日期\tID\t代码\t股票\t归因\t股数\t买入价\t复算标记价\t毛收益\t买入费\t卖出费\t卖出印花税\t总费用\t净收益\t积分复算\t计划卖日\t交易日间隔\t口径")
    legacy = []
    for row in pre["latestShorts"]:
        result = print_row(days[0], row, row["settlePrice"], "旧价不变；次日追溯扣费")
        legacy.append((row, result))
    print("# 旧仓扣费总实盈", sum(x[2] for _, x in legacy), "归属", scores(((r, x[3]) for r, x in legacy), "deepseek"))
    for day, data, partner in ((days[1], old, "deepseek"), (days[2], new, "gpt")):
        net_total = Decimal(0)
        hypothetical = []
        buy_fees = Decimal(0)
        rows = data["shorts"]
        mismatch = []
        for row in rows:
            gap = trading_gap(row["runDate"], row["plannedSellDate"])
            assert gap == row["sellAfterTradingDays"] and 1 <= gap <= 3
            assert row["status"] == "pending" and row["points"] is None and row["settleDate"] is None
            assert row["market"] == "A股" and row["shares"] % 100 == 0 and row["attribution"]
            fees, gross, net, points = print_row(day, row, row["price"], "浮动；实际未计分", gap)
            if any(row["fees"][k] != v for k, v in fees.items()) or row["profit"] != net or row["grossProfit"] != gross:
                mismatch.append(row["id"])
            hypothetical.append((row, points))
            net_total += net
            buy_fees += fees["buyTotal"]
        cost = sum(yuan(Decimal(row["baselinePrice"]) * row["shares"]) for row in rows)
        print("# 当日汇总", day, "浮动", net_total, "买入金额含费", cost + buy_fees, "计划", dict(Counter(r["plannedSellDate"] for r in rows)), "假设积分", scores(hypothetical, partner), "费用/净利差异ID", mismatch)
        acc = data["account"]
        assert acc["cash"] + acc["holdingsValue"] - acc["estimatedSellFees"] == acc["totalAssets"]
        assert acc["startingCash"] + acc["realizedProfit"] + acc["unrealizedProfit"] == acc["totalAssets"]
        assert net_total + sum(row["profit"] for row in data["jointLongLines"]) == acc["unrealizedProfit"]
    proxy = {r["symbol"]: r["baselinePrice"] for r in new["shorts"]}
    matched = []
    for row in old["shorts"]:
        if row["symbol"] in proxy:
            result = print_row(days[2], row, proxy[row["symbol"]], "同代码新仓开盘价代算；非成交凭证", 1)
            matched.append((row, result))
    realized_delta = new["account"]["realizedProfit"] - old["account"]["realizedProfit"]
    partial_net = sum(x[2] for _, x in matched)
    print("# 五笔候选合计", partial_net, "候选积分", scores(((r, x[3]) for r, x in matched), "deepseek"))
    print("# 汇总已实现差额", realized_delta, "剩余三笔隐含净额", realized_delta - partial_net)
    print("# 当日积分汇总增量", {r["player"]: r["dayScore"] for r in new["players"]})


if __name__ == "__main__":
    main()
