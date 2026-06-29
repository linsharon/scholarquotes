# Admin 引言 (Quotes) moderation tab

Adds a **引言** tab to `web/admin-portal.html` (served at `admin.researchic.com`)
for moderating user-submitted quotes. All calls use the existing shared admin
key via the page's `adminKeyHeaders()` helper.

The tab provides:
- **待审核 / 已通过 / 已拒绝** queues (approve, reject, edit, delete)
- a **举报队列** (report queue) with resolve / dismiss / delete actions
- a pending-count badge in the tab label

## Four insertion points

**1. Tab button** — after the FAQ tab button:
```html
<button class="tab-btn" onclick="switchTab('quotes',this)">引言 <span class="tab-count" id="quotes-pending-count">0</span></button>
```

**2. Tab panel** — after the `panel-faqs` div:
```html
<div class="panel" id="panel-quotes"><div class="loading">加载中…</div></div>
```

**3. `switchTab()` dispatch** — add inside the function:
```js
if (name === 'quotes') loadQuotesAdmin();
```

**4. Initial badge** — add `refreshQuotesBadge()` to the `loadAll()` Promise.all:
```js
await Promise.all([loadPending(), loadAllReviews(), loadCards(), loadTimeline(), loadCourses(), refreshQuotesBadge()]);
```

Then paste the contents of [`quotes-admin.js`](quotes-admin.js) into the page's
`<script>`. It relies on helpers already defined in `admin-portal.html`:
`API`, `adminKeyHeaders()`, `escHtml()`, and the `.cms-card` / `.action-btn` /
`.btn-edit` / `.btn-delete` styles.
