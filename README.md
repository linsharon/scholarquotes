# Scholar Quotes

**A user-generated collection of memorable quotations from research-methodology
books.** Part of the [Researchic](https://researchic.com) ecosystem, served at
**https://quotes.researchic.com**.

Everyone can browse the collection; registered Researchic users can submit
quotes. Every submission is moderated (pending → approved → rejected) before it
appears publicly.

> 中文标语：**分享阅读学术专著的喜悦** · 按书目浏览 · 注册/登录后可投稿

---

## How it fits into Researchic

Scholar Quotes is **not** a standalone product — it reuses Researchic's existing
infrastructure rather than duplicating it:

| Concern        | Reused from Researchic                                                    |
| -------------- | ------------------------------------------------------------------------ |
| Authentication | Shared `researchic_token` JWT cookie (`domain=.researchic.com`). Any `*.researchic.com` page authenticates by calling `api.researchic.com` with `credentials: 'include'`. No separate auth. |
| Database       | The same async SQLAlchemy / Postgres instance behind `api.researchic.com`. Tables are namespaced `sq_*`. |
| Backend        | FastAPI app; the router auto-discovers `routers/quotes.py`.              |
| Admin          | `admin.researchic.com` (admin-portal) gains an **引言** moderation tab.   |

Because of this, the backend modules in this repo are **drop-in files for the
Researchic monorepo** (`linsharon/researchworkspace`), not a self-contained
service. This repo is the source-of-truth / development home for the Scholar
Quotes website; see [Integration](deploy/integration-notes.md) for exactly
where each file lives in the monorepo.

---

## Repository layout

```
frontend/
  quotes.html          Self-contained SPA → deployed to web/quotes.html (served at /srv/www)
backend/
  models/quotes.py     SQLAlchemy models (sq_* tables) → app/backend/models/quotes.py
  routers/quotes.py    FastAPI router (/api/quotes)      → app/backend/routers/quotes.py
admin/
  README.md            The 引言 moderation tab (snippet + integration notes)
deploy/
  nginx-quotes.researchic.com.conf   nginx server block for the subdomain
  integration-notes.md               Monorepo wiring: model registration, CORS, nginx
```

---

## Architecture

- **Frontend** — one self-contained `quotes.html` (no build step) matching the
  Researchic design language (DM Sans + Lora, accent `#4E97D1`, ink `#10243A`).
  A History-API router resolves all routes client-side; nginx serves
  `quotes.html` for every path so deep links work.

  Routes: `/` (book-bookmark shelf, 3 per row) · `/book/:id` · `/quote/:id` ·
  `/author/:slug` · `/tag/:slug` · `/reader/:id` · `/search` · `/submit`.

- **Backend** — `routers/quotes.py` mounted at `/api/quotes`, models in
  `models/quotes.py`. Public reads are open; submit/like/report require the JWT;
  admin moderation is guarded by the shared admin key (`x-admin-key`).

### Data model (`sq_*`, normalized)

| Table              | Purpose                                                        |
| ------------------ | ------------------------------------------------------------- |
| `sq_authors`       | One row per author; slug-addressable author page              |
| `sq_books`         | One row per book (optional cover, ISBN/DOI placeholders)      |
| `sq_quotes`        | The quotation + citation + language + moderation status + counts |
| `sq_quote_authors` | Ordered M:N quote ↔ author                                     |
| `sq_tags`          | Topic tags, slug-addressable                                  |
| `sq_quote_tags`    | M:N quote ↔ tag                                                |
| `sq_likes`         | One like per (quote, user)                                     |
| `sq_reports`       | Moderation reports                                             |
| `sq_views`         | Append-only view log (cached count on `sq_quotes`)            |

Authors and tags are **slug-deduped and reused** across submissions, so the same
author/book is never re-typed (the submit form has an existing-book picker that
auto-fills authors + citation).

---

## API reference (`/api/quotes`)

### Public
| Method & path | Description |
| ------------- | ----------- |
| `GET /api/quotes` | List approved quotes. Query: `page`, `page_size`, `sort` (`newest`/`most_liked`/`most_viewed`/`random`), `author`, `tag`, `book`, `language`, `reader`, `q` (full-text). |
| `GET /api/quotes/{id}` | Quote detail (counts a view). |
| `GET /api/quotes/books` · `GET /api/quotes/books/{id}` | Book shelf / book detail (+ aggregated authors & citation). |
| `GET /api/quotes/authors` · `GET /api/quotes/authors/{slug}` | Author browse / author page. |
| `GET /api/quotes/tags` | Tag cloud with counts. |
| `GET /api/quotes/readers/{user_id}` | Reader profile + their quotes + total likes. |

### Authenticated (JWT cookie / Bearer)
| Method & path | Description |
| ------------- | ----------- |
| `POST /api/quotes` | Submit a quote (status = pending; rate-limited). Accepts `book_id` to reuse an existing book. |
| `POST /api/quotes/{id}/like` | Toggle like. |
| `POST /api/quotes/{id}/report` | Report a quote (guests allowed; rate-limited). |
| `POST /api/quotes/upload-cover` | Upload a book-cover image. |

### Admin (`x-admin-key` header)
| Method & path | Description |
| ------------- | ----------- |
| `GET /api/quotes/admin/list?status=` | Queue by status. |
| `POST /api/quotes/admin/{id}/approve` · `/reject` | Moderate. |
| `PATCH /api/quotes/admin/{id}` · `DELETE /api/quotes/admin/{id}` | Edit / delete. |
| `GET /api/quotes/admin/reports` · `POST /api/quotes/admin/reports/{id}/resolve` | Report queue. |

---

## Deploying

1. Copy the files into the Researchic monorepo (see
   [integration-notes](deploy/integration-notes.md)).
2. Register the models, add the nginx server block, and add
   `https://quotes.researchic.com` to the backend `CORS_ALLOW_ORIGINS`.
3. Recreate the backend (to load CORS env) and restart nginx (single-file
   bind-mount has an inode trap — `restart`, not `reload`). Tables auto-create
   on boot.
4. Add a DNS record for `quotes` pointing at the same host as the other
   subdomains. TLS is covered by the existing `*.researchic.com` wildcard cert.

---

## Roadmap

Comments, collections / favorites, BibTeX / DOI / Zotero import, server-rendered
per-quote OG meta for crawlers, semantic search.

---

🤖 Backend/frontend authored with [Claude Code](https://claude.com/claude-code).
