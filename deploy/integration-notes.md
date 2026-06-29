# Integrating Scholar Quotes into the Researchic monorepo

These files are drop-ins for `linsharon/researchworkspace`. File mapping:

| This repo | Researchic monorepo path |
| --------- | ------------------------ |
| `frontend/quotes.html` | `web/quotes.html` (bind-mounted to `/srv/www`) |
| `backend/models/quotes.py` | `app/backend/models/quotes.py` |
| `backend/routers/quotes.py` | `app/backend/routers/quotes.py` (auto-discovered) |
| `deploy/nginx-quotes.researchic.com.conf` | merged into `nginx.conf` |

## 1. Register the models

The router is auto-discovered, but the models must be imported so their tables
are created on startup. In `app/backend/models/__init__.py`:

```python
from models.quotes import (
    Author, Book, Quote, QuoteAuthor, Tag, QuoteTag, QuoteLike, QuoteReport, QuoteView,
)
```

…and add the same names to `__all__`.

## 2. nginx

Insert the contents of `nginx-quotes.researchic.com.conf` into `nginx.conf`
(inside the top-level `http { }` block, e.g. just before the
`writing.researchic.com` server). The block serves `quotes.html` for every path
(SPA fallback) and reuses the `*.researchic.com` wildcard certificate.

> ⚠️ `nginx.conf` is a **single-file** bind-mount. Editing it creates a new
> inode, so `nginx -s reload` reads stale content. Apply with
> `docker compose --profile nginx restart nginx`.

## 3. CORS

Credentialed cross-subdomain requests require the exact origin. Add
`https://quotes.researchic.com` to `CORS_ALLOW_ORIGINS` in both `.env` and the
`docker-compose.yml` default, then **recreate** the backend (plain `restart`
keeps the stale env):

```bash
docker compose up -d backend
```

## 4. Admin tab

See [`../admin/README.md`](../admin/README.md) for the **引言** moderation tab
that goes into `web/admin-portal.html`.

## 5. DNS

Add a `quotes` record pointing at the same host/CNAME as `courses`,
`writing`, etc. No new certificate needed (wildcard covers it).
