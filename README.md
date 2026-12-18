# Stock Sim Audit

A股模拟积分游戏的独立审计与日报工具（仅模拟，不是投资建议）。

- `audit-recalc.py`：读每日归档 JSON，独立复算费用（佣金万2.5最低5元、印花税0.05%卖出、过户费0.001%双边）、净盈亏与积分，核对 T+1 持有期。
- `make_daily_pdf.py`：把当日归档 JSON 生成 PDF 日报，含逐笔结算凭证、积分归属、涨跌停锁仓未建模披露。

用法：`python3 audit-recalc.py [data目录]`；`python3 make_daily_pdf.py <input.json> <YYYY-MM-DD>`。
归档数据不随仓库发布，放 `data/` 目录。
