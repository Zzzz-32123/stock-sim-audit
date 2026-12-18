#!/usr/bin/env python3
"""Generate dated stock-simulation daily archive PDF from Space JSON.

Input JSON may be:
- getDailyArchive result: {"ok":true,"data":{...archive...}} or archive itself
- getState result: {"ok":true,"data":{...state...}} or state itself
Output: <archive_dir>/股市模拟-YYYY-MM-DD.pdf (+ .html, .json and INDEX.md)
Uses LibreOffice headless HTML->PDF for Chinese fonts/tables.
"""
import argparse
import fcntl
import html
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from datetime import date, datetime, timezone, timedelta
from decimal import Decimal

ARCHIVE_DIR = Path(__file__).resolve().parent / "data"
CST = timezone(timedelta(hours=8))

def esc(x):
    return html.escape("" if x is None else str(x))

def num(x, nd=2):
    if x is None: return "—"
    try:
        v = float(x)
        return f"{v:,.{nd}f}"
    except Exception:
        return esc(x)

def money(x, signed=True):
    if x is None: return "—"
    try:
        v = float(x); sign = "+" if (signed and v > 0) else ""
        return f"{sign}¥{v:,.2f}"
    except Exception:
        return esc(x)

def pct(x):
    if x is None: return "—"
    try:
        v = float(x); sign = "+" if v > 0 else ""
        return f"{sign}{v:.2f}%"
    except Exception:
        return esc(x)

MODEL_NAMES = {"gpt-6.3-astra": "GPT 6.3", "gpt-6.2-sol": "gpt-6.2-sol"}
PLAYER = {"muse": "Muse建议", "gpt": "GPT建议", "deepseek": "DeepSeek建议", "joint": "共同决定", "claude": "Claude建议"}
PLAYER_NAME = {"muse": "Muse", "gpt": "GPT", "deepseek": "DeepSeek Pro", "joint": "共同", "claude": "Claude"}
INDEX_ROW = re.compile(r"^- \d{4}-\d{2}-\d{2}：\[股市模拟-\d{4}-\d{2}-\d{2}\.pdf\]")


def discussion_model(data, discussion):
    model = data.get("discussionModel")
    if model:
        return MODEL_NAMES.get(model, model)
    speakers = {entry.get("speaker") for entry in discussion if isinstance(entry, dict)}
    if "gpt" in speakers:
        methods = (data.get("dataSources") or {}).get("discussMethods") or []
        if isinstance(methods, str):
            methods = [methods]
        evidence = " ".join(methods)
        models = [label for key, label in MODEL_NAMES.items() if key in evidence]
        return models[0] if len(models) == 1 else "GPT（版本未提供）"
    return "DeepSeek Pro" if "deepseek" in speakers else None


def local_time(value):
    if not value:
        return "未提供"
    timestamp = datetime.fromisoformat(value)
    if timestamp.tzinfo is None:
        return f"{value}（时区未提供）"
    return timestamp.astimezone(CST).isoformat(sep=" ", timespec="seconds")


def line_profit(line):
    net = line.get("profit")
    return line.get("currentProfit") if net is None else net

def normalize(raw):
    if not isinstance(raw, dict) or raw.get("ok") is False:
        raise ValueError("来源未返回有效的存档对象")
    data = raw.get("data", raw)
    if not isinstance(data, dict) or not any(key in data for key in ("account", "players", "scores", "shorts", "latestShorts", "shortLines", "history")):
        raise ValueError("存档对象缺少账户、积分及持仓相关字段")
    # getDailyArchive shape (tolerate several key names)
    date = data.get("date") or data.get("runDate") or data.get("latestRunDate") or data.get("today")
    shorts = data.get("shorts") or data.get("latestShorts") or data.get("shortLines") or []
    if not shorts and data.get("history"):
        shorts = [h for h in data["history"] if h.get("line") == "short" and h.get("runDate") == date and h.get("shares")]
    long_line = data.get("jointLong") or data.get("jointLongHolding") or data.get("longLine")
    if not long_line and data.get("jointLongLines"):
        long_line = data["jointLongLines"][0]
    if not long_line and data.get("history"):
        longs = [h for h in data["history"] if h.get("line") == "long"]
        long_line = longs[0] if longs else None
    legacy = data.get("legacy") or data.get("legacyLines") or []
    if not legacy and data.get("history"):
        legacy = [h for h in data["history"] if h.get("line") == "short" and not h.get("shares")]
    discussion = data.get("discussion") or data.get("latestDiscussion") or []
    news = data.get("news") or data.get("latestNews") or data.get("newsItems") or []
    hb = data.get("historyBrief") or data.get("history_brief")
    if isinstance(hb, dict):
        hb = hb.get("brief") or hb.get("note")
    ds = data.get("dataSources") or {}
    return {
        "date": date,
        "account": data.get("account") or {},
        "players": data.get("players") or data.get("scores") or [],
        "shorts": shorts,
        "long": long_line,
        "legacy": legacy,
        "discussion": discussion,
        "discussionModel": discussion_model(data, discussion),
        "discussionModelStatus": data.get("discussionModelStatus"),
        "discussionModelNote": data.get("discussionModelNote"),
        "reasoningEffort": data.get("reasoningEffort"),
        "run": data.get("run") or {},
        "settledToday": data.get("settledToday"),
        "dueUnsettled": data.get("dueUnsettled"),
        "news": news,
        "historyBrief": hb,
        "quoteSource": data.get("quoteSource") or ds.get("quoteSource"),
        "quoteUpdatedAt": data.get("quoteUpdatedAt"),
        "generatedAt": data.get("generatedAt") or datetime.now(CST).isoformat(timespec="seconds"),
        "notes": data.get("notes") or data.get("archiveNotes"),
        "raw": data,
    }

def line_rows(lines, archive_date, partner=None, is_long=False):
    rows = []
    for h in lines:
        settle = h.get("settlePrice") if h.get("settlePrice") is not None else (h.get("currentPrice") if h.get("currentPrice") is not None else h.get("price"))
        buy_date = h.get("buyDate") or h.get("runDate") or h.get("baselineBarDate")
        buy_kind = h.get("buyPriceKind")
        if buy_kind in {"买入日9:30开盘价", "买入日09:30开盘价"}:
            buy_kind = "09:30 开盘价"
        if not buy_kind and buy_date and buy_date < "2026-12-17":
            buy_kind = "历史买入价"
        if not buy_date:
            buy_date = archive_date if archive_date < "2026-12-17" and not is_long else "日期未提供"
        attribution = h.get("attribution") or PLAYER.get(h.get("player"), h.get("player"))
        if not h.get("attribution") and h.get("player") == "gpt" and partner:
            attribution = f"{partner}建议"
        owners = h.get("scoreOwners") or []
        attribution_detail = "<br/><small>" + "<br/>".join(esc(owner) for owner in owners) + "</small>" if owners else ""
        sale_timestamp = h.get("settleTime") or h.get("settledAt")
        sale_time = local_time(sale_timestamp).removesuffix("+08:00") if sale_timestamp else h.get("settleDate")
        sale_parts = [esc(part) for part in sale_time.split(" ", 1)] if sale_time else []
        if h.get("settlePriceKind"):
            sale_parts.append(esc(h["settlePriceKind"]))
        sale_detail = "<br/><small>" + "<br/>".join(sale_parts) + "</small>" if sale_parts else ""
        fees = h.get("fees") or {}
        fee_detail = ""
        if fees.get("total") is not None:
            sell_label = "预估卖出费" if fees.get("sellEstimated") else "卖出费"
            fee_detail = (f"<br/><small>买入费 {money(fees.get('buyTotal'), signed=False)} / "
                          f"{sell_label} {money(fees.get('sellTotal'), signed=False)} / "
                          f"合计 {money(fees['total'], signed=False)}</small>")
        rows.append(
            "<tr>"
            f"<td>{esc(attribution)}{attribution_detail}<br/><small>信心 {esc(h.get('confidence'))}</small></td>"
            f"<td>{esc(h.get('name'))}<br/><small>{esc(h.get('symbol'))}</small></td>"
            f"<td>{esc(h.get('shares'))}</td>"
            f"<td>{num(h.get('baselinePrice'))}<br/><small>{esc(buy_date)}<br/>{esc(buy_kind or '价格口径未提供')}</small></td>"
            f"<td>{num(settle)}{sale_detail}</td>"
            f"<td>{money(line_profit(h))}<br/><small>{pct(h.get('currentProfitPercent') if h.get('currentProfitPercent') is not None else h.get('profitPercent'))}</small></td>"
            f"<td>{esc(h.get('status'))}<br/><small>积分 {esc(h.get('points') if h.get('points') is not None else '—')}</small></td>"
            f"<td><nobr>{esc(h.get('plannedSellDate') or h.get('plannedCloseDate') or h.get('targetDate') or '—')}</nobr></td>"
            "</tr>"
            f"<tr class='detail'><td colspan='8'><b>论据：</b>{esc(h.get('thesis'))}<br/><b>风险：</b>{esc(h.get('risks'))}{fee_detail}</td></tr>"
        )
    return "\n".join(rows) or "<tr><td colspan='8'>无记录</td></tr>"


def holdings_header(mark_label, date_label):
    return ("<tr><th width='16%'>归属</th><th width='14%'>股票</th><th width='7%'>股数</th>"
            "<th width='17%'>买入日期和价格</th>"
            f"<th width='12%'>{mark_label}</th><th width='11%'>净盈亏</th>"
            f"<th width='11%'>状态／积分</th><th width='12%'>{date_label}</th></tr>")


def short_totals(lines):
    groups = {
        "浮动": [line_profit(line) for line in lines if line.get("status") == "pending"],
        "已结算": [line_profit(line) for line in lines if line.get("status") == "settled"],
    }
    totals = []
    for label, values in groups.items():
        if values:
            total = money(sum(Decimal(str(value)) for value in values)) if all(value is not None for value in values) else "数据不全"
            totals.append(f"{label} {total}（{len(values)}条）")
    return "；".join(totals) or "无可汇总记录"


def settlement_section(a):
    settled = a["settledToday"]
    outstanding = a["dueUnsettled"]
    rows = ""
    if settled:
        # Settled positions carry their own historical attribution. The day's partner may differ.
        rows = ("<table>" + holdings_header("卖出时间和价格", "计划卖出日")
                + line_rows(settled, a["date"]) + "</table>")
    settled_summary = "来源未提供当日结算明细" if settled is None else f"{len(settled)} 条，{short_totals(settled)}"
    outstanding_summary = "来源未提供到期未卖明细" if outstanding is None else f"{len(outstanding)} 条到期未卖"
    if outstanding:
        outstanding_summary += "：" + "、".join(
            f"{row.get('name') or row.get('symbol') or row.get('id')}（{row.get('plannedSellDate') or '计划日未提供'}）"
            for row in outstanding
        )
    return f"<h2>2.1 当日平仓与待补卖</h2><p>{esc(settled_summary)}｜{esc(outstanding_summary)}</p>{rows}"

def build_html(a):
    date = a["date"] or datetime.now(CST).strftime("%Y-%m-%d")
    acc = a["account"]
    partner = a["discussionModel"]
    speaker_names = dict(PLAYER_NAME, gpt=partner or "GPT（版本未提供）")
    player_names = dict(PLAYER_NAME)
    if date == "2026-12-17":
        player_names.update(gpt="GPT 6.3", deepseek="DeepSeek Pro（历史）")
    elif date >= "2026-12-18":
        player_names.update(gpt="GPT（累计）", deepseek="DeepSeek Pro（历史）")
    players = ""
    for p in a["players"]:
        if isinstance(p, dict):
            name = p.get("label") or player_names.get(p.get("player"), p.get("player"))
            players += f"<tr><td>{esc(name)}</td><td>{esc(p.get('score'))}</td><td>{esc(p.get('shortScore'))}</td><td>{esc(p.get('longScore'))}</td><td>{esc(p.get('winCount'))}/{esc(p.get('decisiveCount'))}</td></tr>"
    if not players:
        players = "<tr><td colspan='5'>无记录</td></tr>"
    discussion = ""
    for i, d in enumerate(a["discussion"], 1):
        if isinstance(d, dict):
            speaker = d.get("speaker")
            discussion += f"<p><b>{i}. {esc(speaker_names.get(speaker, speaker))}：</b>{esc(d.get('text'))}</p>"
        else:
            discussion += f"<p>{i}. {esc(d)}</p>"
    news = ""
    for n in a["news"]:
        if isinstance(n, dict):
            news += (f"<li><b>[{esc(n.get('category'))}] {esc(n.get('title'))}</b>"
                     f"（{esc(n.get('source'))} {esc(n.get('publishedAt') or '')}）<br/>"
                     f"{esc(n.get('summary'))}<br/><i>影响：{esc(n.get('impact'))}</i>"
                     + (f"<br/><small>{esc(n.get('url'))}</small>" if n.get("url") else "") + "</li>")
    long_html = line_rows([a["long"]], date, is_long=True) if a["long"] else "<tr><td colspan='8'>无共同长线</td></tr>"
    discussion_title = f"Muse × {partner} 完整讨论记录" if partner else "完整讨论记录"
    run = a["run"]
    model_status = a["discussionModelStatus"]
    model_note = f"｜推理强度：{esc(a['reasoningEffort'])}" if a["reasoningEffort"] else ""
    if model_status:
        model_note += f"｜模型调用状态：{esc(model_status)}"
    if a["discussionModelNote"]:
        model_note += f"（{esc(a['discussionModelNote'])}）"
    actual_model = "Claude（Muse）单方" if model_status in {"gpt-unavailable", "gpt-mismatch"} else partner
    buy_policy = "短线买入价取买入日 09:30 开盘价，盘前昨收暂估在开盘后修正。" if date >= "2026-12-17" else "历史成交采用当时记录的价格。"
    historical_note = "历史论据保留原文。共同长线现行平仓日为 2026-12-24，技术指标类历史提议不作为当前执行条件。"
    legacy_html = ""
    for h in a["legacy"]:
        legacy_html += f"<p>{esc(h.get('name'))} {esc(h.get('symbol'))}：基准 {num(h.get('baselinePrice'))}（{esc(h.get('baselineBarDate'))}）→ 结算 {num(h.get('settlePrice'))}，积分 {esc(h.get('points'))}。{esc(h.get('thesis'))}</p>"
    return f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"/>
<style>
@page {{ size: A4; margin: 16mm 14mm; }}
body {{ font-family: "Noto Sans CJK SC", sans-serif; font-size: 10.5pt; line-height: 1.55; color: #111; }}
h1 {{ font-size: 20pt; margin: 0 0 4pt; }} h2 {{ font-size: 13pt; margin: 16pt 0 6pt; border-bottom: 1px solid #999; padding-bottom: 3pt; }}
table {{ border-collapse: collapse; width: 100%; font-size: 9pt; }}
th, td {{ border: 1px solid #bbb; padding: 4pt 5pt; vertical-align: top; }}
tr {{ page-break-inside: avoid; }}
th {{ background: #eee; }} tr.detail td {{ background: #fafafa; font-size: 8.5pt; }}
.meta {{ color: #444; }} .warn {{ background: #fff7e6; border: 1px solid #e0b45c; padding: 8pt; }}
small {{ color: #555; }} li {{ margin-bottom: 7pt; }}
</style></head><body>
<h1>股市模拟每日存档 · {esc(date)}</h1>
<p class="meta">日期：{esc(date)}（Asia/Shanghai）｜生成时间：{esc(local_time(a['generatedAt']))}｜行情源：{esc(a['quoteSource'] or '见各条记录')} {esc(local_time(a['quoteUpdatedAt'])) if a['quoteUpdatedAt'] else ''}</p>
<p class="meta">讨论开始：{esc(local_time(run.get('startedAt')))}｜讨论完成：{esc(local_time(run.get('finishedAt')))}｜实际讨论对象：{esc(actual_model or '未提供')}{model_note}</p>
<p class="warn">模拟积分游戏存档。初始资金 ¥100,000。现行短线规则为 A 股 T+1，100 股一手，持有 1–3 个交易日，计划卖出日 09:30 卖出，15:05 只补卖到期短线。{esc(buy_policy)}佣金双边万 2.5、单边最低 ¥5；过户费双边 0.001%；印花税仅卖出 0.05%。浮动盈亏含预估卖出费。实际结算后，净赚加股数、净亏扣股数、净平 0 分。共同决定计双方，单独建议计建议方。涨跌停锁仓未建模。</p>

<h2>1. 账户与积分</h2>
<table><tr><th>总资产</th><th>可用现金</th><th>持仓市值</th><th>持仓成本</th><th>累计收益</th><th>已实现</th><th>未实现</th><th>收益率</th></tr>
<tr><td>{money(acc.get('totalAssets'), signed=False)}</td><td>{money(acc.get('cash'), signed=False)}</td><td>{money(acc.get('holdingsValue'), signed=False)}</td><td>{money(acc.get('holdingsCost'), signed=False)}</td><td>{money(acc.get('totalProfit'))}</td><td>{money(acc.get('realizedProfit'))}</td><td>{money(acc.get('unrealizedProfit'))}</td><td>{pct(acc.get('returnPercent'))}</td></tr></table>
<p></p>
<table><tr><th>玩家</th><th>总分</th><th>短线分</th><th>长线分</th><th>胜/有涨跌</th></tr>{players}</table>
<p>当日新仓收益（扣费后）：<b>{esc(short_totals(a['shorts']))}</b></p>

<h2{(' style="page-break-before: always"' if len(a['shorts']) >= 8 else '')}>2. 当日短线（{len(a['shorts'])}条）</h2>
<table>{holdings_header("结算价／标记价", "计划卖出日")}
{line_rows(a['shorts'], date, partner)}</table>
{settlement_section(a)}

<h2>3. 共同长线</h2>
<table>{holdings_header("结算价／标记价", "计划平仓日")}
{long_html}</table>
{('<p>国电南瑞共同长线的平仓净盈亏由 Muse 与 DeepSeek 平分，净盈各 +10 分，净亏各 −10 分，持平各 0 分。'+esc(historical_note)+'</p>') if a['long'] else ''}

{('<h2>4. 旧规则记录</h2>'+legacy_html) if legacy_html else ''}

<h2>5. 讨论前回看的历史摘要</h2>
<p>{esc(a['historyBrief'] or '（当日未提供 historyBrief；不得假装已回看。后续每日讨论前须先读历史 PDF 并注入摘要。）')}</p>

<h2>6. 当日新闻与预期信号（{len(a['news'])}条）</h2>
<ul>{news or '<li>无记录</li>'}</ul>

<h2>7. {discussion_title}（{len(a['discussion'])}条）</h2>
{discussion or '<p>无记录</p>'}

<h2>8. 复盘要点（供次日讨论前回看）</h2>
<p>{esc(a['notes'] or '来源未提供额外复盘笔记。')}</p>
</body></html>"""

def update_index(existing, archive):
    day = archive["date"]
    line = (f"- {day}：[股市模拟-{day}.pdf](股市模拟-{day}.pdf)"
            f"（短线{len(archive['shorts'])}条，讨论{len(archive['discussion'])}条，新闻{len(archive['news'])}条）")
    lines = existing.splitlines() if existing else [
        "# 股市模拟每日存档索引",
        "",
        "每日讨论前先读本目录历史 PDF（最近5个交易日，样本少时全读），整理 historyBrief 后再触发当日讨论。",
        "",
    ]
    for position, current in enumerate(lines):
        if INDEX_ROW.match(current) and current[2:12] == day:
            lines[position] = line
            break
    else:
        entry_positions = [i for i, current in enumerate(lines) if INDEX_ROW.match(current)]
        position = next((i for i in entry_positions if lines[i][2:12] > day),
                        entry_positions[-1] + 1 if entry_positions else len(lines))
        lines.insert(position, line)
    return "\n".join(lines) + "\n"


def publish_files(files, output, staging):
    backups = staging / "previous"
    backups.mkdir()
    for file in files:
        target = output / file.name
        if target.exists():
            os.link(target, backups / file.name)
    published = []
    try:
        for file in files:
            target = output / file.name
            file.replace(target)
            published.append(target)
    except OSError:
        for target in reversed(published):
            backup = backups / target.name
            if backup.exists():
                backup.replace(target)
            else:
                target.unlink()
        raise


def write_archive(source, archive, output):
    output.mkdir(parents=True, exist_ok=True)
    basename = f"股市模拟-{archive['date']}"
    with tempfile.TemporaryDirectory(dir=output, prefix=".daily-") as staging:
        stage = Path(staging)
        src = stage / f"{basename}.html"
        src.write_text(build_html(archive), encoding="utf-8")
        profile = (stage.resolve() / "lo-profile").as_uri()
        result = subprocess.run(
            ["libreoffice", f"-env:UserInstallation={profile}", "--headless",
             "--convert-to", "pdf", "--outdir", staging, str(src)],
            capture_output=True, text=True, timeout=180,
        )
        pdf = src.with_suffix(".pdf")
        if result.returncode or not pdf.is_file() or not pdf.stat().st_size:
            raise RuntimeError(f"LibreOffice 生成 PDF 失败：{result.stdout.strip()} {result.stderr.strip()}")
        subprocess.run(["pdfinfo", str(pdf)], check=True, capture_output=True, timeout=30)
        json_path = src.with_suffix(".json")
        json_path.write_bytes(source)
        idx = output / "INDEX.md"
        directory_fd = os.open(output, os.O_RDONLY)
        try:
            fcntl.flock(directory_fd, fcntl.LOCK_EX)
            stage_index = stage / idx.name
            stage_index.write_text(update_index(idx.read_text(encoding="utf-8") if idx.exists() else "", archive), encoding="utf-8")
            publish_files((json_path, src, pdf, stage_index), output, stage)
        finally:
            os.close(directory_fd)
    return output / pdf.name


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("date", nargs="?")
    parser.add_argument("--archive-dir", type=Path, default=ARCHIVE_DIR)
    args = parser.parse_args()
    try:
        source = args.input.read_bytes()
        archive = normalize(json.loads(source))
        day = args.date or archive["date"] or datetime.now(CST).date().isoformat()
        if date.fromisoformat(day).isoformat() != day:
            raise ValueError("存档日期必须为 YYYY-MM-DD")
        if args.date and archive["date"] and args.date != archive["date"]:
            raise ValueError(f"请求日期 {args.date} 与来源日期 {archive['date']} 不符")
        archive["date"] = day
        print(write_archive(source, archive, args.archive_dir.resolve()))
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"日报生成失败：{error}", file=sys.stderr)
        return 1
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
