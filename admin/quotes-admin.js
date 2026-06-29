// Scholar Quotes 引言 moderation — paste into the <script> of web/admin-portal.html.
// Depends on existing helpers: API, adminKeyHeaders(), escHtml(), and the
// .cms-card / .action-btn / .btn-edit / .btn-delete styles already in that page.

// ── SCHOLAR QUOTES MODERATION（引言审核）──────────────────────
let _quotesStatus = 'pending';
let _quotesView = 'list'; // 'list' | 'reports'
async function refreshQuotesBadge() {
  try {
    const res = await fetch(API + '/api/quotes/admin/list?status=pending&page_size=1', { headers: adminKeyHeaders() });
    if (res.ok) { const d = await res.json(); const b = document.getElementById('quotes-pending-count'); if (b) b.textContent = d.total || 0; }
  } catch (e) {}
}
async function loadQuotesAdmin() {
  const panel = document.getElementById('panel-quotes');
  panel.innerHTML = '<div class="loading">加载中…</div>';
  const tabs = ['pending','approved','rejected'];
  const head = `
    <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:16px;align-items:center;">
      ${tabs.map(s => `<button class="action-btn ${_quotesView==='list'&&_quotesStatus===s?'btn-edit':''}" onclick="setQuotesStatus('${s}')">${({pending:'待审核',approved:'已通过',rejected:'已拒绝'})[s]}</button>`).join('')}
      <span style="width:1px;height:18px;background:var(--border);"></span>
      <button class="action-btn ${_quotesView==='reports'?'btn-edit':''}" onclick="showQuoteReports()">举报队列</button>
    </div>`;
  try {
    if (_quotesView === 'reports') {
      const res = await fetch(API + '/api/quotes/admin/reports?status=open', { headers: adminKeyHeaders() });
      const reports = res.ok ? await res.json() : [];
      panel.innerHTML = head + (reports.length ? reports.map(r => `
        <div class="cms-card" style="align-items:flex-start;">
          <div style="flex:1;min-width:0;">
            <div style="font-size:.78rem;color:var(--accent);margin-bottom:4px;">举报 #${r.id} · 原因：${escHtml(r.reason)} · 引言 #${r.quote_id}（${escHtml(r.quote_status||'')}）</div>
            <div style="font-size:.85rem;line-height:1.6;">${escHtml(r.quote_excerpt||'')}…</div>
            ${r.detail ? `<div style="font-size:.78rem;color:var(--muted);margin-top:4px;">备注：${escHtml(r.detail)}</div>` : ''}
          </div>
          <div class="cms-actions" style="flex-shrink:0;">
            <button class="action-btn btn-edit" onclick="resolveReport(${r.id},'resolved')">✓ 处理</button>
            <button class="action-btn" onclick="resolveReport(${r.id},'dismiss')">忽略</button>
            <button class="action-btn btn-delete" onclick="deleteQuote(${r.quote_id})">✕ 删除引言</button>
          </div>
        </div>`).join('') : '<div class="empty">没有待处理的举报</div>');
      return;
    }
    const res = await fetch(API + '/api/quotes/admin/list?status=' + _quotesStatus + '&page_size=50', { headers: adminKeyHeaders() });
    const data = res.ok ? await res.json() : { items: [], total: 0 };
    panel.innerHTML = head + (data.items.length ? data.items.map(renderQuoteAdminCard).join('') : '<div class="empty">暂无引言</div>');
  } catch (e) { panel.innerHTML = head + '<div class="empty">加载失败</div>'; }
}
function setQuotesStatus(s) { _quotesView = 'list'; _quotesStatus = s; loadQuotesAdmin(); }
function showQuoteReports() { _quotesView = 'reports'; loadQuotesAdmin(); }
function renderQuoteAdminCard(q) {
  const authors = (q.authors || []).map(a => escHtml(a.name)).join('、');
  const tags = (q.tags || []).map(t => `#${escHtml(t.name)}`).join(' ');
  const actions = [];
  if (q.status !== 'approved') actions.push(`<button class="action-btn btn-edit" onclick="moderateQuote(${q.id},'approve')">✓ 通过</button>`);
  if (q.status !== 'rejected') actions.push(`<button class="action-btn" onclick="moderateQuote(${q.id},'reject')">✕ 拒绝</button>`);
  actions.push(`<button class="action-btn btn-edit" onclick='openQuoteEdit(${JSON.stringify(q).replace(/'/g,"&#39;")})'>✎ 编辑</button>`);
  actions.push(`<button class="action-btn btn-delete" onclick="deleteQuote(${q.id})">删除</button>`);
  return `
    <div class="cms-card" style="align-items:flex-start;">
      <div style="flex:1;min-width:0;">
        <div style="font-family:Georgia,serif;font-size:.95rem;line-height:1.7;white-space:pre-wrap;">“${escHtml(q.body)}”</div>
        <div style="font-size:.78rem;color:var(--muted);margin-top:6px;line-height:1.7;">
          作者：${authors || '—'}<br>出处：${escHtml(q.citation)}<br>
          读者：${escHtml(q.reader && q.reader.name || '匿名')} · 语言：${escHtml(q.language)} · ♥${q.like_count||0} · 👁${q.view_count||0}${tags ? ' · '+tags : ''}
        </div>
      </div>
      <div class="cms-actions" style="flex-shrink:0;flex-direction:column;gap:6px;">${actions.join('')}</div>
    </div>`;
}
async function moderateQuote(id, action) {
  try {
    const res = await fetch(API + `/api/quotes/admin/${id}/${action}`, { method: 'POST', headers: adminKeyHeaders() });
    if (!res.ok) throw new Error();
    loadQuotesAdmin(); refreshQuotesBadge();
  } catch (e) { alert('操作失败'); }
}
async function deleteQuote(id) {
  if (!confirm('确认删除这条引言？此操作不可恢复。')) return;
  try {
    const res = await fetch(API + `/api/quotes/admin/${id}`, { method: 'DELETE', headers: adminKeyHeaders() });
    if (!res.ok) throw new Error();
    loadQuotesAdmin(); refreshQuotesBadge();
  } catch (e) { alert('删除失败'); }
}
async function resolveReport(id, action) {
  try {
    const res = await fetch(API + `/api/quotes/admin/reports/${id}/resolve?action=${action}`, { method: 'POST', headers: adminKeyHeaders() });
    if (!res.ok) throw new Error();
    loadQuotesAdmin();
  } catch (e) { alert('操作失败'); }
}
function openQuoteEdit(q) {
  const body = prompt('编辑引言内容：', q.body);
  if (body === null) return;
  const citation = prompt('编辑出处：', q.citation);
  if (citation === null) return;
  fetch(API + `/api/quotes/admin/${q.id}`, {
    method: 'PATCH', headers: adminKeyHeaders(true),
    body: JSON.stringify({ body, citation })
  }).then(res => { if (!res.ok) throw new Error(); loadQuotesAdmin(); }).catch(() => alert('保存失败'));
}
