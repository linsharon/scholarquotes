"""Scholar Quotes API — powers https://quotes.researchic.com

Public browsing/search is open to everyone; submitting, liking and reporting
require a logged-in Researchic user (shared ``researchic_token`` JWT cookie).
Moderation endpoints are guarded by the shared admin key, matching the
``cms`` / ``courses`` admin convention used elsewhere in this project.

Route ordering note: literal sub-paths (``/authors``, ``/tags`` …) are declared
before the ``/{quote_id}`` numeric route so they are matched first.
"""

import hashlib
import re
import unicodedata
import uuid
from pathlib import Path
from typing import List, Optional

from core.config import settings
from core.database import get_db
from dependencies.auth import get_current_user, get_optional_user
from fastapi import (
    APIRouter,
    Depends,
    File,
    Header,
    HTTPException,
    Request,
    UploadFile,
)
from fastapi.responses import FileResponse
from models.quotes import (
    QUOTE_STATUS_APPROVED,
    QUOTE_STATUS_PENDING,
    QUOTE_STATUS_REJECTED,
    QUOTE_STATUSES,
    REPORT_STATUS_DISMISSED,
    REPORT_STATUS_OPEN,
    REPORT_STATUS_RESOLVED,
    Author,
    Book,
    Quote,
    QuoteAuthor,
    QuoteLike,
    QuoteReport,
    QuoteTag,
    QuoteView,
    Tag,
)
from pydantic import BaseModel, Field, field_validator
from schemas.auth import UserResponse
from services.rate_limit import rate_limiter
from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter(prefix="/api/quotes", tags=["quotes"])

# Cover-image uploads share the same on-disk strategy as course images.
UPLOAD_DIR = Path("/app/uploads/quotes")
try:
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
except PermissionError:
    UPLOAD_DIR = Path("/tmp/uploads/quotes")
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

ALLOWED_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif"}
MAX_BODY_LEN = 20_000
MAX_CITATION_LEN = 2_000
ALLOWED_LANGUAGES = {"en", "zh", "other"}
ALLOWED_REPORT_REASONS = {"spam", "inaccurate", "copyright", "offensive", "other"}


# ── Admin guard ───────────────────────────────────────────
def check_admin(key: Optional[str]):
    if key != settings.admin_review_key:
        raise HTTPException(status_code=403, detail="Forbidden")


# ── Slug helpers ──────────────────────────────────────────
_INITIAL_RE = re.compile(r"^[A-Za-z]\.?$")


def slugify(value: str) -> str:
    """Produce a URL-friendly slug. ASCII names become hyphenated lowercase with
    single-letter initials dropped (``Norman K. Denzin`` -> ``norman-denzin``).
    Non-ASCII (e.g. CJK) word characters are preserved so Chinese authors still
    get a stable, addressable slug."""
    tokens = [t for t in re.split(r"\s+", (value or "").strip()) if t and not _INITIAL_RE.match(t)]
    cleaned = " ".join(tokens) if tokens else (value or "").strip()
    cleaned = unicodedata.normalize("NFKC", cleaned).lower()
    # Keep unicode word chars; collapse everything else to hyphens.
    cleaned = re.sub(r"[^\w]+", "-", cleaned, flags=re.UNICODE).strip("-")
    return cleaned or "x"


async def _unique_slug(db: AsyncSession, model, base: str) -> str:
    """Return ``base`` or ``base-2``/``base-3``… so the slug column stays unique."""
    slug = base
    n = 1
    while True:
        existing = (await db.execute(select(model).where(model.slug == slug))).scalar_one_or_none()
        if existing is None:
            return slug
        n += 1
        slug = f"{base}-{n}"


def _hash_ip(request: Request) -> Optional[str]:
    client = request.client.host if request.client else None
    fwd = request.headers.get("x-forwarded-for")
    ip = (fwd.split(",")[0].strip() if fwd else None) or client
    if not ip:
        return None
    return hashlib.sha256(ip.encode("utf-8")).hexdigest()


# ── Schemas ───────────────────────────────────────────────
class AuthorIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    affiliation: Optional[str] = Field(None, max_length=500)
    external_url: Optional[str] = Field(None, max_length=1000)

    @field_validator("name")
    @classmethod
    def _strip_name(cls, v: str) -> str:
        v = (v or "").strip()
        if not v:
            raise ValueError("Author name is required")
        return v


class BookIn(BaseModel):
    title: Optional[str] = Field(None, max_length=500)
    cover_image_url: Optional[str] = Field(None, max_length=1000)


class QuoteIn(BaseModel):
    body: str = Field(..., min_length=1, max_length=MAX_BODY_LEN)
    citation: str = Field(..., min_length=1, max_length=MAX_CITATION_LEN)
    language: str = "en"
    authors: List[AuthorIn] = Field(..., min_length=1)
    tags: List[str] = Field(default_factory=list)
    book: Optional[BookIn] = None
    book_id: Optional[int] = None  # submit under an existing book (skips re-typing)
    reader_external_url: Optional[str] = Field(None, max_length=1000)

    @field_validator("language")
    @classmethod
    def _lang(cls, v: str) -> str:
        v = (v or "en").strip().lower()
        return v if v in ALLOWED_LANGUAGES else "other"

    @field_validator("body", "citation")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = (v or "").strip()
        if not v:
            raise ValueError("Field cannot be empty")
        return v


class QuoteEdit(BaseModel):
    body: Optional[str] = Field(None, max_length=MAX_BODY_LEN)
    citation: Optional[str] = Field(None, max_length=MAX_CITATION_LEN)
    language: Optional[str] = None
    status: Optional[str] = None
    moderation_note: Optional[str] = None


class ReportIn(BaseModel):
    reason: str = "other"
    detail: Optional[str] = Field(None, max_length=2000)

    @field_validator("reason")
    @classmethod
    def _reason(cls, v: str) -> str:
        v = (v or "other").strip().lower()
        return v if v in ALLOWED_REPORT_REASONS else "other"


# ── Serialization helpers (batched to avoid N+1) ──────────
async def _authors_for_quotes(db: AsyncSession, quote_ids: List[int]) -> dict:
    if not quote_ids:
        return {}
    rows = (
        await db.execute(
            select(QuoteAuthor, Author)
            .join(Author, Author.id == QuoteAuthor.author_id)
            .where(QuoteAuthor.quote_id.in_(quote_ids))
            .order_by(QuoteAuthor.quote_id, QuoteAuthor.position, QuoteAuthor.id)
        )
    ).all()
    out: dict = {}
    for qa, author in rows:
        out.setdefault(qa.quote_id, []).append(
            {
                "id": author.id,
                "name": author.name,
                "slug": author.slug,
                "affiliation": author.affiliation,
                "external_url": author.external_url,
            }
        )
    return out


async def _tags_for_quotes(db: AsyncSession, quote_ids: List[int]) -> dict:
    if not quote_ids:
        return {}
    rows = (
        await db.execute(
            select(QuoteTag, Tag)
            .join(Tag, Tag.id == QuoteTag.tag_id)
            .where(QuoteTag.quote_id.in_(quote_ids))
            .order_by(QuoteTag.quote_id, Tag.name)
        )
    ).all()
    out: dict = {}
    for qt, tag in rows:
        out.setdefault(qt.quote_id, []).append({"id": tag.id, "name": tag.name, "slug": tag.slug})
    return out


async def _books_for_quotes(db: AsyncSession, book_ids: List[int]) -> dict:
    ids = [b for b in book_ids if b]
    if not ids:
        return {}
    rows = (await db.execute(select(Book).where(Book.id.in_(ids)))).scalars().all()
    return {
        b.id: {"id": b.id, "title": b.title, "cover_image_url": b.cover_image_url}
        for b in rows
    }


async def _liked_set(db: AsyncSession, user: Optional[UserResponse], quote_ids: List[int]) -> set:
    if not user or not quote_ids:
        return set()
    rows = (
        await db.execute(
            select(QuoteLike.quote_id).where(
                QuoteLike.user_id == user.id, QuoteLike.quote_id.in_(quote_ids)
            )
        )
    ).scalars().all()
    return set(rows)


async def serialize_quotes(
    db: AsyncSession, quotes: List[Quote], user: Optional[UserResponse] = None
) -> List[dict]:
    quote_ids = [q.id for q in quotes]
    authors_map = await _authors_for_quotes(db, quote_ids)
    tags_map = await _tags_for_quotes(db, quote_ids)
    books_map = await _books_for_quotes(db, [q.book_id for q in quotes])
    liked = await _liked_set(db, user, quote_ids)

    result = []
    for q in quotes:
        result.append(
            {
                "id": q.id,
                "body": q.body,
                "citation": q.citation,
                "language": q.language,
                "status": q.status,
                "authors": authors_map.get(q.id, []),
                "tags": tags_map.get(q.id, []),
                "book": books_map.get(q.book_id) if q.book_id else None,
                "reader": {
                    "id": q.reader_user_id,
                    "name": q.reader_name,
                    "external_url": q.reader_external_url,
                    "profile_url": "https://workspace.researchic.com/profile",
                },
                "like_count": q.like_count or 0,
                "view_count": q.view_count or 0,
                "liked": q.id in liked,
                "created_at": q.created_at.isoformat() if q.created_at else None,
            }
        )
    return result


# ══ PUBLIC: BROWSE / SEARCH ════════════════════════════════
@router.get("")
@router.get("/")
async def list_quotes(
    request: Request,
    page: int = 1,
    page_size: int = 20,
    sort: str = "newest",
    author: Optional[str] = None,   # author slug
    tag: Optional[str] = None,      # tag slug
    book: Optional[int] = None,     # book id
    language: Optional[str] = None,
    reader: Optional[str] = None,   # reader user id
    q: Optional[str] = None,        # full-text search
    db: AsyncSession = Depends(get_db),
    user: Optional[UserResponse] = Depends(get_optional_user),
):
    page = max(1, page)
    page_size = min(max(1, page_size), 50)

    stmt = select(Quote).where(Quote.status == QUOTE_STATUS_APPROVED)

    if language and language.lower() in ALLOWED_LANGUAGES:
        stmt = stmt.where(Quote.language == language.lower())
    if reader:
        stmt = stmt.where(Quote.reader_user_id == reader)
    if book:
        stmt = stmt.where(Quote.book_id == book)
    if author:
        a = (await db.execute(select(Author).where(Author.slug == author))).scalar_one_or_none()
        if not a:
            return {"items": [], "page": page, "page_size": page_size, "total": 0, "has_more": False}
        sub = select(QuoteAuthor.quote_id).where(QuoteAuthor.author_id == a.id)
        stmt = stmt.where(Quote.id.in_(sub))
    if tag:
        t = (await db.execute(select(Tag).where(Tag.slug == tag))).scalar_one_or_none()
        if not t:
            return {"items": [], "page": page, "page_size": page_size, "total": 0, "has_more": False}
        sub = select(QuoteTag.quote_id).where(QuoteTag.tag_id == t.id)
        stmt = stmt.where(Quote.id.in_(sub))
    if q:
        like = f"%{q.strip()}%"
        author_ids = select(Author.id).where(Author.name.ilike(like))
        author_quote_ids = select(QuoteAuthor.quote_id).where(QuoteAuthor.author_id.in_(author_ids))
        tag_ids = select(Tag.id).where(Tag.name.ilike(like))
        tag_quote_ids = select(QuoteTag.quote_id).where(QuoteTag.tag_id.in_(tag_ids))
        stmt = stmt.where(
            or_(
                Quote.body.ilike(like),
                Quote.citation.ilike(like),
                Quote.reader_name.ilike(like),
                Quote.id.in_(author_quote_ids),
                Quote.id.in_(tag_quote_ids),
            )
        )

    # Total count (over the same filter set).
    total = (await db.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()

    # Sorting.
    if sort == "most_liked":
        stmt = stmt.order_by(Quote.like_count.desc(), Quote.id.desc())
    elif sort == "most_viewed":
        stmt = stmt.order_by(Quote.view_count.desc(), Quote.id.desc())
    elif sort == "random":
        stmt = stmt.order_by(func.random())
    else:  # newest
        stmt = stmt.order_by(Quote.created_at.desc(), Quote.id.desc())

    stmt = stmt.offset((page - 1) * page_size).limit(page_size)
    quotes = (await db.execute(stmt)).scalars().all()
    items = await serialize_quotes(db, quotes, user)
    return {
        "items": items,
        "page": page,
        "page_size": page_size,
        "total": total,
        "has_more": page * page_size < total,
    }


@router.get("/authors")
async def list_authors(
    q: Optional[str] = None, limit: int = 100, db: AsyncSession = Depends(get_db)
):
    """List authors that have at least one approved quote, with quote counts."""
    limit = min(max(1, limit), 500)
    approved_quote_ids = select(Quote.id).where(Quote.status == QUOTE_STATUS_APPROVED)
    cnt = func.count(QuoteAuthor.quote_id).label("cnt")
    stmt = (
        select(Author, cnt)
        .join(QuoteAuthor, QuoteAuthor.author_id == Author.id)
        .where(QuoteAuthor.quote_id.in_(approved_quote_ids))
        .group_by(Author.id)
        .order_by(cnt.desc(), Author.name)
        .limit(limit)
    )
    if q:
        stmt = stmt.where(Author.name.ilike(f"%{q.strip()}%"))
    rows = (await db.execute(stmt)).all()
    return [
        {
            "id": a.id,
            "name": a.name,
            "slug": a.slug,
            "affiliation": a.affiliation,
            "external_url": a.external_url,
            "quote_count": c,
        }
        for a, c in rows
    ]


@router.get("/authors/{slug}")
async def author_detail(
    slug: str,
    db: AsyncSession = Depends(get_db),
    user: Optional[UserResponse] = Depends(get_optional_user),
):
    author = (await db.execute(select(Author).where(Author.slug == slug))).scalar_one_or_none()
    if not author:
        raise HTTPException(status_code=404, detail="Author not found")

    quote_ids = (
        await db.execute(select(QuoteAuthor.quote_id).where(QuoteAuthor.author_id == author.id))
    ).scalars().all()
    quotes = []
    readers: dict = {}
    if quote_ids:
        rows = (
            await db.execute(
                select(Quote)
                .where(Quote.id.in_(quote_ids), Quote.status == QUOTE_STATUS_APPROVED)
                .order_by(Quote.created_at.desc())
            )
        ).scalars().all()
        quotes = await serialize_quotes(db, rows, user)
        for r in rows:
            if r.reader_user_id not in readers:
                readers[r.reader_user_id] = {
                    "id": r.reader_user_id,
                    "name": r.reader_name,
                    "profile_url": "https://workspace.researchic.com/profile",
                }
    return {
        "author": {
            "id": author.id,
            "name": author.name,
            "slug": author.slug,
            "affiliation": author.affiliation,
            "external_url": author.external_url,
        },
        "quotes": quotes,
        "readers": list(readers.values()),
        "quote_count": len(quotes),
    }


@router.get("/tags")
async def list_tags(db: AsyncSession = Depends(get_db)):
    """List tags with approved-quote counts (for tag browsing / cloud)."""
    approved_quote_ids = select(Quote.id).where(Quote.status == QUOTE_STATUS_APPROVED)
    cnt = func.count(QuoteTag.quote_id).label("cnt")
    rows = (
        await db.execute(
            select(Tag, cnt)
            .join(QuoteTag, QuoteTag.tag_id == Tag.id)
            .where(QuoteTag.quote_id.in_(approved_quote_ids))
            .group_by(Tag.id)
            .order_by(cnt.desc(), Tag.name)
        )
    ).all()
    return [{"id": t.id, "name": t.name, "slug": t.slug, "quote_count": c} for t, c in rows]


@router.get("/books")
async def list_books(
    q: Optional[str] = None, limit: int = 30, db: AsyncSession = Depends(get_db)
):
    """List books already in the collection, each with a representative citation
    and author list, so contributors can submit under an existing book without
    re-typing. Only books that already carry at least one quote are returned."""
    limit = min(max(1, limit), 100)
    stmt = select(Book)
    if q:
        stmt = stmt.where(Book.title.ilike(f"%{q.strip()}%"))
    books = (await db.execute(stmt.limit(limit))).scalars().all()
    if not books:
        return []
    book_ids = [b.id for b in books]

    # Representative quote per book: newest APPROVED. Books with no approved quote
    # are omitted (nothing public to show / nothing useful to prefill).
    qrows = (
        await db.execute(
            select(Quote)
            .where(Quote.book_id.in_(book_ids), Quote.status == QUOTE_STATUS_APPROVED)
            .order_by(Quote.book_id, Quote.created_at.desc())
        )
    ).scalars().all()
    rep: dict = {}
    counts: dict = {}
    for qq in qrows:
        counts[qq.book_id] = counts.get(qq.book_id, 0) + 1
        if qq.book_id not in rep:
            rep[qq.book_id] = qq  # newest approved (rows are newest-first per book)

    authors_map = await _authors_for_quotes(db, [r.id for r in rep.values()])
    out = []
    for b in books:
        rq = rep.get(b.id)
        if not rq:
            continue
        out.append(
            {
                "id": b.id,
                "title": b.title,
                "cover_image_url": b.cover_image_url,
                "citation": rq.citation,
                "authors": authors_map.get(rq.id, []),
                "quote_count": counts.get(b.id, 0),
            }
        )
    # Busiest shelves first (then alphabetical) for a tidy home grid.
    out.sort(key=lambda x: (-x["quote_count"], x["title"].lower()))
    return out


@router.get("/books/{book_id}")
async def book_detail(
    book_id: int,
    db: AsyncSession = Depends(get_db),
    user: Optional[UserResponse] = Depends(get_optional_user),
):
    """A single book + all its approved quotes, plus the union of authors (used by
    the book page and to pre-select the book on the submit form)."""
    book = (await db.execute(select(Book).where(Book.id == book_id))).scalar_one_or_none()
    if not book:
        raise HTTPException(status_code=404, detail="Book not found")
    rows = (
        await db.execute(
            select(Quote)
            .where(Quote.book_id == book_id, Quote.status == QUOTE_STATUS_APPROVED)
            .order_by(Quote.created_at.desc())
        )
    ).scalars().all()
    quotes = await serialize_quotes(db, rows, user)
    # Union of authors across the book's quotes, in first-seen order.
    authors: list = []
    seen = set()
    for qd in quotes:
        for a in qd["authors"]:
            if a["slug"] not in seen:
                seen.add(a["slug"])
                authors.append(a)
    return {
        "book": {"id": book.id, "title": book.title, "cover_image_url": book.cover_image_url},
        "authors": authors,
        "citation": rows[0].citation if rows else "",
        "quotes": quotes,
        "quote_count": len(quotes),
    }


@router.get("/readers/{user_id}")
async def reader_profile(
    user_id: str,
    db: AsyncSession = Depends(get_db),
    user: Optional[UserResponse] = Depends(get_optional_user),
):
    rows = (
        await db.execute(
            select(Quote)
            .where(Quote.reader_user_id == user_id, Quote.status == QUOTE_STATUS_APPROVED)
            .order_by(Quote.created_at.desc())
        )
    ).scalars().all()
    if not rows:
        raise HTTPException(status_code=404, detail="Reader not found")
    total_likes = sum((r.like_count or 0) for r in rows)
    quotes = await serialize_quotes(db, rows, user)
    return {
        "reader": {
            "id": user_id,
            "name": rows[0].reader_name,
            "external_url": rows[0].reader_external_url,
            "profile_url": "https://workspace.researchic.com/profile",
        },
        "quotes": quotes,
        "quote_count": len(quotes),
        "total_likes": total_likes,
    }


# ── Cover image upload / serve ────────────────────────────
@router.post("/upload-cover")
async def upload_cover(
    file: UploadFile = File(...),
    current_user: UserResponse = Depends(get_current_user),
):
    """Authenticated users may upload one book-cover image per submission."""
    if file.content_type not in ALLOWED_IMAGE_TYPES:
        raise HTTPException(status_code=400, detail="Only JPG / PNG / WebP / GIF are supported")
    content = await file.read()
    if len(content) / (1024 * 1024) > 2:
        raise HTTPException(status_code=400, detail="Image exceeds the 2 MB limit")
    suffix = Path(file.filename or "cover.jpg").suffix.lower() or ".jpg"
    if suffix not in {".jpg", ".jpeg", ".png", ".webp", ".gif"}:
        suffix = ".jpg"
    filename = f"{uuid.uuid4().hex}{suffix}"
    (UPLOAD_DIR / filename).write_bytes(content)
    return {"url": f"https://api.researchic.com/api/quotes/images/{filename}"}


@router.get("/images/{filename}")
async def serve_cover(filename: str):
    if "/" in filename or "\\" in filename or ".." in filename:
        raise HTTPException(status_code=400, detail="Invalid filename")
    path = UPLOAD_DIR / filename
    if not path.exists():
        raise HTTPException(status_code=404, detail="Image not found")
    return FileResponse(path)


# ══ AUTHENTICATED: SUBMIT / LIKE / REPORT ═════════════════
async def _get_or_create_author(db: AsyncSession, data: AuthorIn) -> Author:
    base = slugify(data.name)
    # Reuse an author whose slug matches (same canonical name).
    existing = (await db.execute(select(Author).where(Author.slug == base))).scalar_one_or_none()
    if existing:
        # Honor newly-provided metadata (last write wins); blanks never clobber.
        if data.affiliation:
            existing.affiliation = data.affiliation
        if data.external_url:
            existing.external_url = data.external_url
        return existing
    author = Author(
        slug=await _unique_slug(db, Author, base),
        name=data.name,
        affiliation=data.affiliation,
        external_url=data.external_url,
    )
    db.add(author)
    await db.flush()
    return author


async def _get_or_create_tag(db: AsyncSession, name: str) -> Optional[Tag]:
    name = (name or "").strip()
    if not name:
        return None
    base = slugify(name)
    existing = (await db.execute(select(Tag).where(Tag.slug == base))).scalar_one_or_none()
    if existing:
        return existing
    tag = Tag(slug=await _unique_slug(db, Tag, base), name=name)
    db.add(tag)
    await db.flush()
    return tag


@router.post("", status_code=201)
@router.post("/", status_code=201)
async def create_quote(
    body: QuoteIn,
    request: Request,
    current_user: UserResponse = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Submit a new quote (moderation status = pending)."""
    allowed, _, retry_after = await rate_limiter.allow(
        "quote_submit", current_user.id, max_requests=10, window_seconds=3600
    )
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="Too many submissions, please try again later.",
            headers={"Retry-After": str(retry_after)},
        )

    # Book: either link to an existing one (no re-typing) or create from title.
    book_id = None
    if body.book_id:
        existing_book = (
            await db.execute(select(Book).where(Book.id == body.book_id))
        ).scalar_one_or_none()
        if existing_book is None:
            raise HTTPException(status_code=400, detail="Selected book does not exist")
        book_id = existing_book.id
    elif body.book and (body.book.title or body.book.cover_image_url):
        title = (body.book.title or "").strip()
        if title:
            book = (await db.execute(select(Book).where(Book.title == title))).scalar_one_or_none()
            if not book:
                book = Book(title=title, cover_image_url=body.book.cover_image_url)
                db.add(book)
                await db.flush()
            elif body.book.cover_image_url and not book.cover_image_url:
                book.cover_image_url = body.book.cover_image_url
            book_id = book.id

    quote = Quote(
        body=body.body,
        citation=body.citation,
        language=body.language,
        book_id=book_id,
        reader_user_id=current_user.id,
        reader_name=current_user.name or current_user.email,
        reader_external_url=body.reader_external_url,
        status=QUOTE_STATUS_PENDING,
    )
    db.add(quote)
    await db.flush()

    for idx, author_in in enumerate(body.authors):
        author = await _get_or_create_author(db, author_in)
        db.add(QuoteAuthor(quote_id=quote.id, author_id=author.id, position=idx))

    seen_tag_ids = set()
    for tag_name in body.tags:
        tag = await _get_or_create_tag(db, tag_name)
        if tag and tag.id not in seen_tag_ids:
            db.add(QuoteTag(quote_id=quote.id, tag_id=tag.id))
            seen_tag_ids.add(tag.id)

    await db.commit()
    await db.refresh(quote)
    return {"id": quote.id, "status": quote.status, "message": "Submitted for review"}


@router.post("/{quote_id}/like")
async def toggle_like(
    quote_id: int,
    current_user: UserResponse = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    quote = (await db.execute(select(Quote).where(Quote.id == quote_id))).scalar_one_or_none()
    if not quote or quote.status != QUOTE_STATUS_APPROVED:
        raise HTTPException(status_code=404, detail="Quote not found")
    existing = (
        await db.execute(
            select(QuoteLike).where(
                QuoteLike.quote_id == quote_id, QuoteLike.user_id == current_user.id
            )
        )
    ).scalar_one_or_none()
    if existing:
        await db.execute(delete(QuoteLike).where(QuoteLike.id == existing.id))
        quote.like_count = max(0, (quote.like_count or 0) - 1)
        liked = False
    else:
        db.add(QuoteLike(quote_id=quote_id, user_id=current_user.id))
        quote.like_count = (quote.like_count or 0) + 1
        liked = True
    await db.commit()
    return {"liked": liked, "like_count": quote.like_count}


@router.post("/{quote_id}/report")
async def report_quote(
    quote_id: int,
    body: ReportIn,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: Optional[UserResponse] = Depends(get_optional_user),
):
    quote = (await db.execute(select(Quote).where(Quote.id == quote_id))).scalar_one_or_none()
    if not quote:
        raise HTTPException(status_code=404, detail="Quote not found")
    rl_key = user.id if user else (_hash_ip(request) or "anon")
    allowed, _, retry_after = await rate_limiter.allow(
        "quote_report", rl_key, max_requests=20, window_seconds=3600
    )
    if not allowed:
        raise HTTPException(status_code=429, detail="Too many reports, please try again later.")
    db.add(
        QuoteReport(
            quote_id=quote_id,
            user_id=user.id if user else None,
            reason=body.reason,
            detail=body.detail,
            status=REPORT_STATUS_OPEN,
        )
    )
    quote.report_count = (quote.report_count or 0) + 1
    await db.commit()
    return {"message": "Report received"}


# ══ ADMIN: MODERATION (x-admin-key) ═══════════════════════
@router.get("/admin/list")
async def admin_list(
    status: str = "pending",
    page: int = 1,
    page_size: int = 30,
    x_admin_key: Optional[str] = Header(None),
    db: AsyncSession = Depends(get_db),
):
    check_admin(x_admin_key)
    page = max(1, page)
    page_size = min(max(1, page_size), 100)
    stmt = select(Quote)
    if status in QUOTE_STATUSES:
        stmt = stmt.where(Quote.status == status)
    total = (await db.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
    stmt = stmt.order_by(Quote.created_at.desc()).offset((page - 1) * page_size).limit(page_size)
    quotes = (await db.execute(stmt)).scalars().all()
    items = await serialize_quotes(db, quotes)
    return {"items": items, "total": total, "page": page, "page_size": page_size}


@router.post("/admin/{quote_id}/approve")
async def admin_approve(
    quote_id: int, x_admin_key: Optional[str] = Header(None), db: AsyncSession = Depends(get_db)
):
    check_admin(x_admin_key)
    quote = (await db.execute(select(Quote).where(Quote.id == quote_id))).scalar_one_or_none()
    if not quote:
        raise HTTPException(status_code=404, detail="Quote not found")
    quote.status = QUOTE_STATUS_APPROVED
    await db.commit()
    return {"id": quote_id, "status": quote.status}


@router.post("/admin/{quote_id}/reject")
async def admin_reject(
    quote_id: int,
    x_admin_key: Optional[str] = Header(None),
    db: AsyncSession = Depends(get_db),
):
    check_admin(x_admin_key)
    quote = (await db.execute(select(Quote).where(Quote.id == quote_id))).scalar_one_or_none()
    if not quote:
        raise HTTPException(status_code=404, detail="Quote not found")
    quote.status = QUOTE_STATUS_REJECTED
    await db.commit()
    return {"id": quote_id, "status": quote.status}


@router.patch("/admin/{quote_id}")
async def admin_edit(
    quote_id: int,
    body: QuoteEdit,
    x_admin_key: Optional[str] = Header(None),
    db: AsyncSession = Depends(get_db),
):
    check_admin(x_admin_key)
    quote = (await db.execute(select(Quote).where(Quote.id == quote_id))).scalar_one_or_none()
    if not quote:
        raise HTTPException(status_code=404, detail="Quote not found")
    if body.body is not None:
        quote.body = body.body.strip()
    if body.citation is not None:
        quote.citation = body.citation.strip()
    if body.language is not None and body.language.lower() in ALLOWED_LANGUAGES:
        quote.language = body.language.lower()
    if body.status is not None and body.status in QUOTE_STATUSES:
        quote.status = body.status
    if body.moderation_note is not None:
        quote.moderation_note = body.moderation_note
    await db.commit()
    return {"id": quote_id, "status": quote.status}


@router.delete("/admin/{quote_id}")
async def admin_delete(
    quote_id: int, x_admin_key: Optional[str] = Header(None), db: AsyncSession = Depends(get_db)
):
    check_admin(x_admin_key)
    quote = (await db.execute(select(Quote).where(Quote.id == quote_id))).scalar_one_or_none()
    if not quote:
        raise HTTPException(status_code=404, detail="Quote not found")
    # Clean up dependent rows (no hard FKs, so do it explicitly).
    await db.execute(delete(QuoteAuthor).where(QuoteAuthor.quote_id == quote_id))
    await db.execute(delete(QuoteTag).where(QuoteTag.quote_id == quote_id))
    await db.execute(delete(QuoteLike).where(QuoteLike.quote_id == quote_id))
    await db.execute(delete(QuoteReport).where(QuoteReport.quote_id == quote_id))
    await db.execute(delete(QuoteView).where(QuoteView.quote_id == quote_id))
    await db.execute(delete(Quote).where(Quote.id == quote_id))
    await db.commit()
    return {"id": quote_id, "deleted": True}


@router.get("/admin/reports")
async def admin_reports(
    status: str = REPORT_STATUS_OPEN,
    x_admin_key: Optional[str] = Header(None),
    db: AsyncSession = Depends(get_db),
):
    check_admin(x_admin_key)
    stmt = select(QuoteReport)
    if status in {REPORT_STATUS_OPEN, REPORT_STATUS_RESOLVED, REPORT_STATUS_DISMISSED}:
        stmt = stmt.where(QuoteReport.status == status)
    reports = (await db.execute(stmt.order_by(QuoteReport.created_at.desc()))).scalars().all()
    quote_ids = list({r.quote_id for r in reports})
    quotes = {}
    if quote_ids:
        rows = (await db.execute(select(Quote).where(Quote.id.in_(quote_ids)))).scalars().all()
        quotes = {q.id: q for q in rows}
    out = []
    for r in reports:
        q = quotes.get(r.quote_id)
        out.append(
            {
                "id": r.id,
                "quote_id": r.quote_id,
                "reason": r.reason,
                "detail": r.detail,
                "status": r.status,
                "created_at": r.created_at.isoformat() if r.created_at else None,
                "quote_excerpt": (q.body[:160] if q else None),
                "quote_status": q.status if q else None,
            }
        )
    return out


@router.post("/admin/reports/{report_id}/resolve")
async def admin_resolve_report(
    report_id: int,
    action: str = "resolved",
    x_admin_key: Optional[str] = Header(None),
    db: AsyncSession = Depends(get_db),
):
    check_admin(x_admin_key)
    report = (
        await db.execute(select(QuoteReport).where(QuoteReport.id == report_id))
    ).scalar_one_or_none()
    if not report:
        raise HTTPException(status_code=404, detail="Report not found")
    report.status = REPORT_STATUS_DISMISSED if action == "dismiss" else REPORT_STATUS_RESOLVED
    await db.commit()
    return {"id": report_id, "status": report.status}


# ══ PUBLIC: DETAIL (declared last so it doesn't shadow sub-paths) ═══
@router.get("/{quote_id}")
async def get_quote(
    quote_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: Optional[UserResponse] = Depends(get_optional_user),
):
    quote = (await db.execute(select(Quote).where(Quote.id == quote_id))).scalar_one_or_none()
    if not quote:
        raise HTTPException(status_code=404, detail="Quote not found")
    # Only approved quotes are public; owners and admins can preview their own.
    is_owner = bool(user and user.id == quote.reader_user_id)
    is_admin = bool(user and user.role == "admin")
    if quote.status != QUOTE_STATUS_APPROVED and not (is_owner or is_admin):
        raise HTTPException(status_code=404, detail="Quote not found")

    # Count a view (best effort, deduped per IP within this request only).
    if quote.status == QUOTE_STATUS_APPROVED:
        quote.view_count = (quote.view_count or 0) + 1
        db.add(
            QuoteView(
                quote_id=quote_id,
                user_id=user.id if user else None,
                ip_hash=_hash_ip(request),
            )
        )
        await db.commit()
        await db.refresh(quote)

    data = (await serialize_quotes(db, [quote], user))[0]
    return data
