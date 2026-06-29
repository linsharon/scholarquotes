"""Scholar Quotes (quotes.researchic.com) data models.

A user-generated collection of memorable quotations from research-methodology
books. Tables are namespaced with the ``sq_`` prefix to avoid collisions with
the rest of the Researchic schema. Relationships are expressed through plain,
indexed id columns (no hard FK constraints) to match the conventions used
elsewhere in this codebase and to stay compatible with the auto-create /
auto-repair table bootstrap in ``core/database.py``.

Normalization overview::

    sq_authors      one row per distinct author (slug-addressable author page)
    sq_books        one row per distinct book (optional cover image)
    sq_quotes       the quotation itself + moderation status + denormalized counts
    sq_quote_authors many-to-many quote<->author with author ordering
    sq_tags         controlled-vocabulary-ish tags (slug-addressable)
    sq_quote_tags   many-to-many quote<->tag
    sq_likes        one row per (quote, user) like  (unique)
    sq_reports      moderation reports against a quote
    sq_views        append-only view log (powers analytics; count cached on quote)
"""

from models.base import BaseModel
from sqlalchemy import (
    Boolean,
    Column,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)


# Moderation states for a quote.
QUOTE_STATUS_PENDING = "pending"
QUOTE_STATUS_APPROVED = "approved"
QUOTE_STATUS_REJECTED = "rejected"
QUOTE_STATUSES = {QUOTE_STATUS_PENDING, QUOTE_STATUS_APPROVED, QUOTE_STATUS_REJECTED}

# Report states.
REPORT_STATUS_OPEN = "open"
REPORT_STATUS_RESOLVED = "resolved"
REPORT_STATUS_DISMISSED = "dismissed"


class Author(BaseModel):
    """A quoted author. Each author has a dedicated aggregation page at
    ``/author/<slug>`` on the front end."""

    __tablename__ = "sq_authors"

    slug = Column(String(160), unique=True, nullable=False, index=True)
    name = Column(String(255), nullable=False, index=True)
    affiliation = Column(String(500), nullable=True)
    external_url = Column(String(1000), nullable=True)  # ORCID / Scholar / homepage…


class Book(BaseModel):
    """A source book. Optional — a quote always carries a free-text citation,
    but may also link to a normalized book row for richer browsing."""

    __tablename__ = "sq_books"

    title = Column(String(500), nullable=False, index=True)
    cover_image_url = Column(String(1000), nullable=True)
    # Future-proofing for the "Optional DOI / ISBN / Zotero metadata" roadmap.
    isbn = Column(String(32), nullable=True)
    doi = Column(String(255), nullable=True)


class Quote(BaseModel):
    """A single quotation."""

    __tablename__ = "sq_quotes"

    body = Column(Text, nullable=False)               # the quote text (Unicode, newlines)
    citation = Column(Text, nullable=False)           # one complete bibliographic citation
    book_id = Column(Integer, nullable=True, index=True)
    language = Column(String(16), nullable=False, default="en", server_default="en", index=True)

    # Contributor ("Reader"). Mirrors users.id (String platform sub).
    reader_user_id = Column(String(255), nullable=False, index=True)
    reader_name = Column(String(255), nullable=True)        # snapshot for display/search
    reader_external_url = Column(String(1000), nullable=True)

    # Moderation.
    status = Column(
        String(16), nullable=False, default=QUOTE_STATUS_PENDING,
        server_default=QUOTE_STATUS_PENDING, index=True,
    )
    moderation_note = Column(Text, nullable=True)

    # Denormalized counters (kept in sync by the router) for cheap sorting.
    like_count = Column(Integer, nullable=False, default=0, server_default="0", index=True)
    view_count = Column(Integer, nullable=False, default=0, server_default="0", index=True)
    report_count = Column(Integer, nullable=False, default=0, server_default="0")


class QuoteAuthor(BaseModel):
    """Ordered many-to-many between a quote and its authors."""

    __tablename__ = "sq_quote_authors"
    __table_args__ = (
        UniqueConstraint("quote_id", "author_id", name="uq_sq_quote_author"),
        Index("ix_sq_quote_authors_author", "author_id"),
    )

    quote_id = Column(Integer, nullable=False, index=True)
    author_id = Column(Integer, nullable=False)
    position = Column(Integer, nullable=False, default=0)  # author ordering within the quote


class Tag(BaseModel):
    """A topic tag, slug-addressable at ``/tag/<slug>``."""

    __tablename__ = "sq_tags"

    slug = Column(String(160), unique=True, nullable=False, index=True)
    name = Column(String(160), nullable=False, index=True)


class QuoteTag(BaseModel):
    """Many-to-many between a quote and its tags."""

    __tablename__ = "sq_quote_tags"
    __table_args__ = (
        UniqueConstraint("quote_id", "tag_id", name="uq_sq_quote_tag"),
        Index("ix_sq_quote_tags_tag", "tag_id"),
    )

    quote_id = Column(Integer, nullable=False, index=True)
    tag_id = Column(Integer, nullable=False)


class QuoteLike(BaseModel):
    """One like per (quote, user)."""

    __tablename__ = "sq_likes"
    __table_args__ = (
        UniqueConstraint("quote_id", "user_id", name="uq_sq_like"),
    )

    quote_id = Column(Integer, nullable=False, index=True)
    user_id = Column(String(255), nullable=False, index=True)


class QuoteReport(BaseModel):
    """A user report against a quote, surfaced in the admin moderation queue."""

    __tablename__ = "sq_reports"

    quote_id = Column(Integer, nullable=False, index=True)
    user_id = Column(String(255), nullable=True, index=True)  # nullable: guests may report
    reason = Column(String(64), nullable=False)               # spam / inaccurate / copyright / other
    detail = Column(Text, nullable=True)
    status = Column(
        String(16), nullable=False, default=REPORT_STATUS_OPEN,
        server_default=REPORT_STATUS_OPEN, index=True,
    )


class QuoteView(BaseModel):
    """Append-only view log. The cached ``Quote.view_count`` is the hot path for
    sorting; this table is retained for future analytics (per-day, per-reader…)."""

    __tablename__ = "sq_views"

    quote_id = Column(Integer, nullable=False, index=True)
    user_id = Column(String(255), nullable=True, index=True)
    ip_hash = Column(String(64), nullable=True, index=True)  # sha256(ip), for dedup/analytics
