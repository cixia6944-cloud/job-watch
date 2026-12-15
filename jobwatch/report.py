"""Render a self-contained dark HTML report."""

from __future__ import annotations

import html
from datetime import datetime, timezone
from typing import Any, Sequence

from .changes import ChangeSet
from .model import DEFAULT_DISPLAY_NAME, Job, list_text, number_text


def _escape(value: Any, fallback: str = "") -> str:
    if value is None or value == "":
        value = fallback
    return html.escape(str(value), quote=True)


def _project_id(job: Job) -> str:
    return str(job.raw.get("projectDisplayId") or job.id)


def _item_type(job: Job) -> str:
    return str(job.raw.get("itemType") or "")


def _rate(job: Job) -> str:
    low = job.rate_min
    high = job.rate_max
    if low is None and high is None:
        return "—"
    if low is None:
        return f"最高 ¥{number_text(high)}/时"
    if high is None:
        return f"¥{number_text(low)}/时起"
    return f"¥{number_text(low)}–{number_text(high)}/时"


def _run_at_text(run_at: datetime) -> str:
    if run_at.tzinfo is None:
        run_at = run_at.replace(tzinfo=timezone.utc)
    return run_at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _recommendation_rows(recommendations: Sequence[Job]) -> str:
    if not recommendations:
        return '<div class="empty">本期没有符合筛选条件的推荐条目。</div>'

    rows = []
    for job in recommendations:
        rows.append(
            "<tr>"
            f'<td class="mono">{_escape(_project_id(job), "—")}</td>'
            f"<td><strong>{_escape(job.title, '未命名招募')}</strong></td>"
            f'<td class="rate">{_rate(job)}</td>'
            f'<td class="number">{_escape(job.applicants, "0")}</td>'
            f"<td>{_escape(_item_type(job), '—')}</td>"
            f"<td>{_escape(list_text(job.tags, ' · '), '—')}</td>"
            "</tr>"
        )
    return (
        '<div class="table-wrap"><table>'
        "<thead><tr>"
        "<th>项目号</th><th>名称</th><th>时薪区间</th>"
        "<th>申请人数</th><th>类型</th><th>领域</th>"
        "</tr></thead>"
        f"<tbody>{''.join(rows)}</tbody>"
        "</table></div>"
    )


def _added_list(added: Sequence[Job]) -> str:
    if not added:
        return '<div class="empty">本期没有新增招募。</div>'

    items = []
    for job in added:
        project_id = _escape(_project_id(job), "—")
        name = _escape(job.title, "未命名招募")
        details = " · ".join(
            part
            for part in [
                _rate(job),
                f"{_escape(job.applicants, '0')} 人申请",
                _escape(_item_type(job), ""),
            ]
            if part
        )
        items.append(
            "<li>"
            f'<span class="project mono">{project_id}</span>'
            f"<strong>{name}</strong>"
            f'<span class="sub">{details}</span>'
            "</li>"
        )
    return f'<ul class="added-list">{"".join(items)}</ul>'


def render_report(
    run_at: datetime,
    change: ChangeSet,
    recommendations: Sequence[Job],
    *,
    display_name: str = DEFAULT_DISPLAY_NAME,
) -> str:
    added = change.added
    gone = change.gone
    status_changed = change.status_changed
    total = change.total
    title = f"{display_name} 招募变更"
    eyebrow = f"{display_name} Watch"

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="color-scheme" content="dark">
  <title>{html.escape(title)}</title>
  <style>
    :root {{
      color-scheme: dark;
      --bg: #0b0e13;
      --panel: #121720;
      --panel-soft: #171d28;
      --line: #283241;
      --text: #edf2f7;
      --muted: #94a3b8;
      --accent: #55d6a6;
      --accent-soft: rgba(85, 214, 166, 0.12);
      --warn: #f5bf65;
      --danger: #ff8c8c;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      background: var(--bg);
      color: var(--text);
      font-family: "Segoe UI", "Microsoft YaHei", system-ui, sans-serif;
      line-height: 1.55;
    }}
    .wrap {{ max-width: 1180px; margin: 0 auto; padding: 44px 24px 64px; }}
    header {{ margin-bottom: 28px; }}
    .eyebrow {{ color: var(--accent); font-size: 12px; letter-spacing: .14em; text-transform: uppercase; }}
    h1 {{ margin: 7px 0 8px; font-size: clamp(28px, 4vw, 44px); line-height: 1.1; letter-spacing: -.025em; }}
    .meta {{ margin: 0; color: var(--muted); font-size: 14px; }}
    .stats {{
      display: grid;
      grid-template-columns: repeat(3, minmax(0, 1fr));
      gap: 12px;
      margin: 26px 0;
    }}
    .stat {{
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 12px;
      padding: 18px 20px;
    }}
    .stat-label {{ color: var(--muted); font-size: 13px; }}
    .stat-value {{ margin-top: 2px; font-size: 34px; font-weight: 700; font-variant-numeric: tabular-nums; }}
    .stat:nth-child(1) .stat-value {{ color: var(--accent); }}
    .stat:nth-child(2) .stat-value {{ color: var(--danger); }}
    .stat:nth-child(3) .stat-value {{ color: var(--warn); }}
    section {{
      margin-top: 16px;
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 14px;
      overflow: hidden;
    }}
    .section-head {{
      display: flex;
      align-items: baseline;
      justify-content: space-between;
      gap: 16px;
      padding: 20px 22px 14px;
    }}
    h2 {{ margin: 0; font-size: 18px; letter-spacing: -.01em; }}
    .count {{ color: var(--muted); font-size: 13px; }}
    .table-wrap {{ overflow-x: auto; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 14px; }}
    th, td {{ padding: 12px 14px; border-top: 1px solid var(--line); text-align: left; vertical-align: top; }}
    th {{ color: var(--muted); font-size: 12px; font-weight: 600; white-space: nowrap; }}
    tbody tr:hover {{ background: var(--panel-soft); }}
    td:first-child, th:first-child {{ padding-left: 22px; }}
    td:last-child, th:last-child {{ padding-right: 22px; }}
    .mono {{ font-family: Consolas, "Cascadia Mono", monospace; font-size: 13px; }}
    .rate {{ color: var(--accent); white-space: nowrap; font-variant-numeric: tabular-nums; }}
    .number {{ font-variant-numeric: tabular-nums; }}
    .empty {{ padding: 20px 22px 24px; color: var(--muted); }}
    details {{ border-top: 1px solid var(--line); }}
    summary {{
      cursor: pointer;
      padding: 18px 22px;
      color: var(--text);
      font-weight: 600;
      list-style: none;
    }}
    summary::-webkit-details-marker {{ display: none; }}
    summary::before {{
      content: "›";
      display: inline-block;
      margin-right: 9px;
      color: var(--accent);
      transition: transform .15s ease;
    }}
    details[open] summary::before {{ transform: rotate(90deg); }}
    summary .count {{ margin-left: 8px; font-weight: 400; }}
    .added-list {{ list-style: none; margin: 0; padding: 0 22px 16px; }}
    .added-list li {{
      display: grid;
      grid-template-columns: minmax(78px, auto) 1fr;
      gap: 2px 12px;
      padding: 11px 0;
      border-top: 1px solid rgba(40, 50, 65, .7);
    }}
    .added-list .project {{ grid-row: 1 / span 2; color: var(--muted); padding-top: 2px; }}
    .added-list .sub {{ color: var(--muted); font-size: 12px; }}
    footer {{ margin-top: 24px; color: var(--muted); font-size: 12px; }}
    footer code {{ color: #c8d2de; }}
    @media (max-width: 720px) {{
      .wrap {{ padding: 28px 14px 44px; }}
      .stats {{ grid-template-columns: 1fr; }}
      .stat {{ padding: 14px 16px; }}
      .stat-value {{ font-size: 28px; }}
      .section-head {{ padding: 17px 16px 12px; }}
      th, td {{ padding: 10px; }}
      td:first-child, th:first-child {{ padding-left: 16px; }}
      td:last-child, th:last-child {{ padding-right: 16px; }}
    }}
  </style>
</head>
<body>
  <main class="wrap">
    <header>
      <div class="eyebrow">{html.escape(eyebrow)}</div>
      <h1>招募广场变更</h1>
      <p class="meta">{_run_at_text(run_at)} · 当前共 {_escape(total)} 条招募</p>
    </header>

    <div class="stats" aria-label="变更概览">
      <div class="stat">
        <div class="stat-label">新增</div>
        <div class="stat-value">{len(added)}</div>
      </div>
      <div class="stat">
        <div class="stat-label">消失</div>
        <div class="stat-value">{len(gone)}</div>
      </div>
      <div class="stat">
        <div class="stat-label">状态变化</div>
        <div class="stat-value">{len(status_changed)}</div>
      </div>
    </div>

    <section aria-labelledby="recommendations-title">
      <div class="section-head">
        <h2 id="recommendations-title">推荐机会</h2>
        <span class="count">{len(recommendations)} 条 · PC · 时薪上限达标 · 关键词命中 · 竞争度优先</span>
      </div>
      {_recommendation_rows(recommendations)}
    </section>

    <section aria-labelledby="added-title">
      <details>
        <summary id="added-title">全部新增 <span class="count">{len(added)}</span></summary>
        {_added_list(added)}
      </details>
    </section>

    <footer>由 <code>jobwatch</code> 生成 · 无外部资源 · 单文件报告</footer>
  </main>
</body>
</html>
"""


__all__ = ["render_report"]
