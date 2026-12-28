"""Self-contained zero-CDN interactive HTML dashboard for Expense AI."""

import html
import json
from typing import Any

from expense_ai.analytics.insights import RecurringSeries
from expense_ai.analytics.merchants import normalize_merchant
from expense_ai.models import CategorizedTransaction
from expense_ai.visuals.ai_cards import SpendingPersona

_FONT_STACK = "Inter, -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif"


def _esc(text: object) -> str:
    return html.escape(str(text), quote=True)


def _safe_script_json(payload: Any) -> str:
    """Serialize JSON safely for inline `<script>` tags (prevents `</script>` breakout)."""
    return json.dumps(payload, separators=(",", ":")).replace("</", "<\\/")


def render_interactive_dashboard_html(
    *,
    transactions: list[CategorizedTransaction],
    yoy_summary: dict[str, Any],
    merchants: list[dict[str, Any]],
    recurring_series: list[RecurringSeries],
    review_queue: dict[str, Any],
    forecast: dict[str, Any],
    persona: SpendingPersona,
    charts: dict[str, str],
    aliases: dict[str, str] | None = None,
) -> str:
    """Build a single-file offline HTML dashboard with embedded charts and PII-redacted data."""
    tx_rows: list[dict[str, Any]] = []
    years_set: set[str] = set()
    categories_set: set[str] = set()
    rails_set: set[str] = set()

    for tx in transactions:
        norm = normalize_merchant(
            tx.description,
            statement_section=tx.statement_section,
            aliases=aliases,
        )
        year = (tx.iso_date or tx.statement_id or "")[:4]
        if year.isdigit() and len(year) == 4:
            years_set.add(year)
        categories_set.add(tx.category)
        rails_set.add(norm.payment_rail.value)
        tx_rows.append(
            {
                "date": tx.iso_date or tx.date,
                "year": year,
                "statement_id": tx.statement_id or "",
                "merchant": norm.merchant_display,
                "rail": norm.payment_rail.value,
                "category": tx.category,
                "amount": round(tx.amount, 2),
                "description": norm.redacted_description,
            }
        )

    recurring_rows = [s.model_dump(mode="json") for s in recurring_series]
    review_items = review_queue.get("items", [])
    review_reasons = sorted({r for item in review_items for r in item.get("reasons", [])})

    data_blob = _safe_script_json(
        {
            "transactions": tx_rows,
            "recurring": recurring_rows,
            "review": review_items,
            "years": sorted(years_set),
            "categories": sorted(categories_set),
            "rails": sorted(rails_set),
            "review_reasons": review_reasons,
        }
    )

    chart_cards = []
    chart_labels = [
        ("wrapped", f"Expense Wrapped ({persona.year})"),
        ("persona", f"Spending Archetype Badge ({persona.year})"),
        ("sankey", "Cash-Flow Sankey"),
        ("yoy", "YoY Category Small-Multiples"),
        ("heatmap", "Daily Spending Heatmap"),
        ("treemap", "Merchant Spend Treemap"),
        ("forecast", "Rolling 12-Month Forecast"),
    ]
    for key, title in chart_labels:
        svg_markup = charts.get(key)
        if not svg_markup:
            continue
        chart_cards.append(
            f'<article class="chart-card" data-chart-key="{_esc(key)}">'
            f'<div class="chart-head"><h3>{_esc(title)}</h3>'
            f'<button type="button" class="btn-ghost" onclick="downloadSvg(\'{_esc(key)}\')">Download SVG</button></div>'
            f'<div class="svg-wrap" id="svg-{_esc(key)}">{svg_markup}</div>'
            f"</article>"
        )

    total_2y = sum(r["amount"] for r in tx_rows)
    step_change_count = sum(1 for s in recurring_series if s.pattern_type == "step_change")
    flagged_count = int(review_queue.get("summary", {}).get("total_flagged", 0))
    projected_12m = float(forecast.get("projected_total", 0.0))

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>Expense AI Explorer · {_esc(persona.year)}</title>
<style>
  :root {{
    --bg: #f4f1ea;
    --surface: #ffffff;
    --ink: #0f172a;
    --muted: #64748b;
    --border: #e2e8f0;
    --accent: #1e3a5f;
    --accent-soft: #e0ecf8;
    --danger-bg: #fee2e2;
    --danger-fg: #991b1b;
    --ok-bg: #dcfce7;
    --ok-fg: #166534;
    --warn-bg: #fef3c7;
    --warn-fg: #92400e;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    background: var(--bg);
    color: var(--ink);
    font-family: {_FONT_STACK};
    line-height: 1.45;
  }}
  .wrap {{ max-width: 1260px; margin: 0 auto; padding: 24px 20px 56px; }}
  header {{
    display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center;
    gap: 12px; margin-bottom: 20px;
  }}
  header h1 {{ margin: 0; font-size: 26px; letter-spacing: -0.02em; }}
  header .sub {{ color: var(--muted); font-size: 13px; }}
  .btn {{
    background: var(--accent); color: #fff; border: none; border-radius: 8px;
    padding: 8px 14px; font-weight: 600; font-size: 13px; cursor: pointer;
  }}
  .btn-ghost {{
    background: transparent; color: var(--accent); border: 1px solid var(--border);
    border-radius: 8px; padding: 5px 10px; font-weight: 600; font-size: 12px; cursor: pointer;
  }}
  .btn-ghost:hover {{ background: var(--accent-soft); }}
  .kpis {{
    display: grid; grid-template-columns: repeat(5, minmax(0, 1fr));
    gap: 12px; margin-bottom: 20px;
  }}
  .kpi {{
    background: var(--surface); border: 1px solid var(--border);
    border-radius: 12px; padding: 14px 16px;
  }}
  .kpi .lbl {{ font-size: 11px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.06em; }}
  .kpi .val {{ font-size: 22px; font-weight: 800; margin-top: 4px; font-variant-numeric: tabular-nums; }}
  .tabs {{
    display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 18px;
    border-bottom: 1px solid var(--border); padding-bottom: 8px;
  }}
  .tab {{
    background: transparent; border: none; border-radius: 8px; padding: 8px 14px;
    font-size: 13px; font-weight: 600; color: var(--muted); cursor: pointer;
  }}
  .tab.active {{ background: var(--accent); color: #fff; }}
  .panel {{ display: none; }}
  .panel.active {{ display: block; }}
  .chart-card {{
    background: var(--surface); border: 1px solid var(--border);
    border-radius: 14px; padding: 14px; margin-bottom: 18px;
  }}
  .chart-head {{
    display: flex; justify-content: space-between; align-items: center;
    margin-bottom: 10px; padding: 0 4px;
  }}
  .chart-head h3 {{ margin: 0; font-size: 15px; }}
  .svg-wrap svg {{ width: 100%; height: auto; display: block; }}
  .toolbar {{
    display: flex; flex-wrap: wrap; gap: 10px; align-items: center;
    background: var(--surface); border: 1px solid var(--border);
    border-radius: 12px; padding: 12px; margin-bottom: 12px;
  }}
  .toolbar input, .toolbar select {{
    padding: 7px 10px; border: 1px solid var(--border); border-radius: 8px;
    font-size: 13px; background: #fff;
  }}
  .toolbar input {{ flex: 1; min-width: 200px; }}
  .table-wrap {{
    overflow-x: auto; background: var(--surface); border: 1px solid var(--border);
    border-radius: 12px;
  }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ padding: 9px 12px; border-bottom: 1px solid var(--border); text-align: left; }}
  th {{ background: #f8fafc; font-size: 11px; text-transform: uppercase; letter-spacing: 0.05em; color: var(--muted); cursor: pointer; user-select: none; }}
  td.num, th.num {{ text-align: right; font-variant-numeric: tabular-nums; }}
  .badge {{ display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 700; margin-right: 4px; }}
  .badge-alert {{ background: var(--danger-bg); color: var(--danger-fg); }}
  .badge-ok {{ background: var(--ok-bg); color: var(--ok-fg); }}
  .badge-warn {{ background: var(--warn-bg); color: var(--warn-fg); }}
  .badge-neutral {{ background: #f1f5f9; color: #334155; }}
  .muted {{ color: var(--muted); font-size: 12px; }}
  @media (max-width: 900px) {{ .kpis {{ grid-template-columns: repeat(2, 1fr); }} }}
  @media print {{
    .tabs, .toolbar, .btn, .btn-ghost {{ display: none !important; }}
    .panel {{ display: block !important; }}
  }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>Expense AI Explorer</h1>
      <div class="sub">{_esc(persona.title)} · Focus Year {_esc(persona.year)} · Offline PII-redacted dashboard ({len(merchants)} merchants)</div>
    </div>
    <button type="button" class="btn" onclick="window.print()">Print / Save PDF</button>
  </header>

  <section class="kpis">
    <div class="kpi"><div class="lbl">{_esc(persona.year)} Spend</div><div class="val">${persona.total_spend:,.2f}</div></div>
    <div class="kpi"><div class="lbl">All-Time Total</div><div class="val">${total_2y:,.2f}</div></div>
    <div class="kpi"><div class="lbl">12M Forecast</div><div class="val">${projected_12m:,.2f}</div></div>
    <div class="kpi"><div class="lbl">Price-Creep Alerts</div><div class="val">{step_change_count}</div></div>
    <div class="kpi"><div class="lbl">Review Queue</div><div class="val">{flagged_count}</div></div>
  </section>

  <nav class="tabs" role="tablist">
    <button type="button" class="tab active" data-tab="charts">Overview &amp; Charts</button>
    <button type="button" class="tab" data-tab="transactions">Transactions ({len(tx_rows)})</button>
    <button type="button" class="tab" data-tab="recurring">Recurring &amp; Price Creep ({len(recurring_rows)})</button>
    <button type="button" class="tab" data-tab="review">Review Queue ({len(review_items)})</button>
  </nav>

  <section id="panel-charts" class="panel active">
    {"".join(chart_cards)}
  </section>

  <section id="panel-transactions" class="panel">
    <div class="toolbar">
      <input type="search" id="tx-search" placeholder="Search merchant or redacted description…"/>
      <select id="tx-year"><option value="">All years</option></select>
      <select id="tx-cat"><option value="">All categories</option></select>
      <select id="tx-rail"><option value="">All rails</option></select>
      <button type="button" class="btn-ghost" onclick="exportTxCsv()">Export Filtered CSV</button>
      <span class="muted" id="tx-summary"></span>
    </div>
    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th data-sort="date">Date</th>
            <th data-sort="merchant">Merchant</th>
            <th data-sort="category">Category</th>
            <th data-sort="rail">Rail</th>
            <th data-sort="amount" class="num">Amount</th>
            <th>Redacted Description</th>
          </tr>
        </thead>
        <tbody id="tx-tbody"></tbody>
      </table>
    </div>
  </section>

  <section id="panel-recurring" class="panel">
    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>Merchant</th>
            <th>Category</th>
            <th>Cadence</th>
            <th>Pattern</th>
            <th class="num">Baseline</th>
            <th class="num">Latest</th>
            <th class="num">Δ%</th>
            <th class="num">Count</th>
            <th>Cycle Flags</th>
          </tr>
        </thead>
        <tbody id="rec-tbody"></tbody>
      </table>
    </div>
  </section>

  <section id="panel-review" class="panel">
    <div class="toolbar">
      <select id="rev-reason"><option value="">All reasons</option></select>
      <span class="muted" id="rev-summary"></span>
    </div>
    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>Date</th>
            <th>Merchant</th>
            <th>Category</th>
            <th class="num">Amount</th>
            <th class="num">Priority</th>
            <th>Reasons</th>
            <th>Redacted Description</th>
          </tr>
        </thead>
        <tbody id="rev-tbody"></tbody>
      </table>
    </div>
  </section>
</div>

<script>
const DATA = {data_blob};
let txSort = {{ key: 'date', dir: 'desc' }};
let filteredTxs = [];

function esc(v) {{
  return String(v == null ? '' : v)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}}
function money(v) {{
  return '$' + Number(v || 0).toLocaleString('en-US', {{ minimumFractionDigits: 2, maximumFractionDigits: 2 }});
}}
function populateSelect(id, values) {{
  const sel = document.getElementById(id);
  values.forEach(v => {{
    const opt = document.createElement('option');
    opt.value = v;
    opt.textContent = v;
    sel.appendChild(opt);
  }});
}}

document.querySelectorAll('.tab').forEach(btn => {{
  btn.addEventListener('click', () => {{
    document.querySelectorAll('.tab').forEach(b => b.classList.remove('active'));
    document.querySelectorAll('.panel').forEach(p => p.classList.remove('active'));
    btn.classList.add('active');
    document.getElementById('panel-' + btn.dataset.tab).classList.add('active');
  }});
}});

function renderTransactions() {{
  const q = document.getElementById('tx-search').value.trim().toLowerCase();
  const yr = document.getElementById('tx-year').value;
  const cat = document.getElementById('tx-cat').value;
  const rail = document.getElementById('tx-rail').value;

  filteredTxs = DATA.transactions.filter(tx => {{
    if (yr && tx.year !== yr) return false;
    if (cat && tx.category !== cat) return false;
    if (rail && tx.rail !== rail) return false;
    if (q && !(tx.merchant.toLowerCase().includes(q) || tx.description.toLowerCase().includes(q))) return false;
    return true;
  }});

  filteredTxs.sort((a, b) => {{
    const av = a[txSort.key], bv = b[txSort.key];
    const cmp = typeof av === 'number' ? av - bv : String(av).localeCompare(String(bv));
    return txSort.dir === 'asc' ? cmp : -cmp;
  }});

  const sum = filteredTxs.reduce((acc, tx) => acc + tx.amount, 0);
  document.getElementById('tx-summary').textContent = `${{filteredTxs.length}} rows · ${{money(sum)}}`;
  document.getElementById('tx-tbody').innerHTML = filteredTxs.map(tx =>
    `<tr>
      <td>${{esc(tx.date)}}</td>
      <td><strong>${{esc(tx.merchant)}}</strong></td>
      <td><span class="badge badge-neutral">${{esc(tx.category)}}</span></td>
      <td>${{esc(tx.rail)}}</td>
      <td class="num">${{money(tx.amount)}}</td>
      <td class="muted">${{esc(tx.description)}}</td>
    </tr>`
  ).join('');
}}

document.querySelectorAll('#panel-transactions th[data-sort]').forEach(th => {{
  th.addEventListener('click', () => {{
    const key = th.dataset.sort;
    if (txSort.key === key) {{
      txSort.dir = txSort.dir === 'asc' ? 'desc' : 'asc';
    }} else {{
      txSort = {{ key, dir: key === 'amount' ? 'desc' : 'asc' }};
    }}
    renderTransactions();
  }});
}});

function renderRecurring() {{
  document.getElementById('rec-tbody').innerHTML = DATA.recurring.map(s => {{
    const cls = s.pattern_type === 'step_change' ? 'badge-alert' : (s.pattern_type === 'fixed_recurring' ? 'badge-ok' : 'badge-neutral');
    const flags = [];
    if (s.duplicate_cycles && s.duplicate_cycles.length) flags.push('Dup: ' + s.duplicate_cycles.join(', '));
    if (s.missed_cycles > 0) flags.push('Missed: ' + s.missed_cycles);
    const sign = s.pct_change > 0 ? '+' : '';
    return `<tr>
      <td><strong>${{esc(s.merchant_display)}}</strong></td>
      <td>${{esc(s.category)}}</td>
      <td>${{esc(s.cadence)}}</td>
      <td><span class="badge ${{cls}}">${{esc(s.pattern_type.replace('_', ' '))}}</span></td>
      <td class="num">${{money(s.baseline_amount)}}</td>
      <td class="num">${{money(s.latest_amount)}}</td>
      <td class="num">${{sign}}${{Number(s.pct_change).toFixed(1)}}%</td>
      <td class="num">${{s.occurrences}}</td>
      <td class="muted">${{esc(flags.join(' · ') || '—')}}</td>
    </tr>`;
  }}).join('');
}}

function renderReview() {{
  const reasonFilter = document.getElementById('rev-reason').value;
  const rows = DATA.review.filter(item => !reasonFilter || (item.reasons || []).includes(reasonFilter));
  document.getElementById('rev-summary').textContent = `${{rows.length}} flagged`;
  document.getElementById('rev-tbody').innerHTML = rows.map(item => {{
    const badges = (item.reasons || []).map(r => {{
      const cls = r.includes('trap') || r.includes('high_value') || r.includes('outlier') ? 'badge-alert' : 'badge-warn';
      return `<span class="badge ${{cls}}">${{esc(r)}}</span>`;
    }}).join('');
    return `<tr>
      <td>${{esc(item.iso_date || '')}}</td>
      <td><strong>${{esc(item.merchant_display)}}</strong></td>
      <td>${{esc(item.category)}}</td>
      <td class="num">${{money(item.amount)}}</td>
      <td class="num">${{Number(item.priority_score || 0).toFixed(1)}}</td>
      <td>${{badges}}</td>
      <td class="muted">${{esc(item.redacted_description)}}</td>
    </tr>`;
  }}).join('');
}}

function exportTxCsv() {{
  const cols = ['date', 'statement_id', 'merchant', 'category', 'rail', 'amount', 'description'];
  const q = v => '"' + String(v == null ? '' : v).replace(/"/g, '""') + '"';
  const lines = [cols.join(',')].concat(filteredTxs.map(tx => cols.map(c => q(tx[c])).join(',')));
  const blob = new Blob([lines.join('\\n')], {{ type: 'text/csv;charset=utf-8' }});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'expense_ai_filtered_transactions.csv';
  a.click();
  URL.revokeObjectURL(a.href);
}}

function downloadSvg(key) {{
  const svg = document.querySelector(`#svg-${{key}} svg`);
  if (!svg) return;
  const blob = new Blob([svg.outerHTML], {{ type: 'image/svg+xml;charset=utf-8' }});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `expense_ai_${{key}}.svg`;
  a.click();
  URL.revokeObjectURL(a.href);
}}

populateSelect('tx-year', DATA.years);
populateSelect('tx-cat', DATA.categories);
populateSelect('tx-rail', DATA.rails);
populateSelect('rev-reason', DATA.review_reasons);
['tx-search', 'tx-year', 'tx-cat', 'tx-rail'].forEach(id => document.getElementById(id).addEventListener('input', renderTransactions));
document.getElementById('rev-reason').addEventListener('change', renderReview);
renderTransactions();
renderRecurring();
renderReview();
</script>
</body>
</html>
"""
