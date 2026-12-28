"""Fragments for a new message (docs/specs/rag.md, docs/specs/rag-hybrid.md, ADR-027, ADR-028).

Hybrid search: the semantic one embeds the message as before; the lexical one (FTS5) searches
only the request, never the pasted content, and only the sources the configuration marks public
right now (plus the local ones, in their own index, if the model is local: ADR-029). Unless the
request is public, the corrections are also matched by text, in memory
from the database (no index on disk: ADR-028), as one more lexical list. The lists are fused with
RRF, and the candidates go through the visibility and
correction checks, the anchor filter, the similarity filter and the section merge before the
RAG_TOP_K and RAG_MAX_TOKENS limits. A message that is mostly pasted content gets nothing.

Never fails the chat: any error gives no fragments, and a missing or broken lexical index only
leaves the search semantic. Neither the terms nor the anchors are logged: they are the user's
message.
"""

import asyncio
import logging
import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol

from app.adapters.rag.lexical import LexicalHit, LexicalReader
from app.core.config import Settings
from app.core.errors import AppError, RemoteEmbedderError
from app.domain.context import text_tokens
from app.domain.rag import CORRECTIONS_SOURCE, RagChunk, Visibility, allowed
from app.domain.rag_query import (
    LexicalQuery,
    anchors_in,
    fts_match_expression,
    is_code,
    parse_query,
    split_message,
)
from app.ports.embeddings import Embedder
from app.ports.feedback import FeedbackRepository
from app.ports.vector_index import SearchHit, VectorIndex
from app.rag.corrections import MAX_QUESTION_CHARS, correction_text, match_corrections
from app.rag.visibility import EffectiveVisibility, LocalOnlyEmbedder

logger = logging.getLogger(__name__)

# Only the start of a long message (a pasted log) is embedded: the question is usually there.
MAX_QUERY_CHARS = 2000
# Tag, number, source and section around each fragment's text.
FRAGMENT_OVERHEAD_TOKENS = 30
# Hits asked of each search per fragment wanted: some fall to the checks below.
_OVERFETCH = 3
RRF_K = 60
# The "more corrections than RAG_CORRECTIONS_LEXICAL_MAX" notice goes once per process.
_over_max_logged = False

# Why a candidate is not sent (shown by rag-search).
DROP_MISSING = "no está en el índice semántico"
DROP_PRIVATE = "fuente privada"
DROP_EMPTY = "sin texto (corrección borrada o cambiada)"
DROP_ANCHORS = "anclas"
DROP_NO_ANCHOR_MATCH = "ancla sin coincidencias"
DROP_MIN_SCORE = "similitud < RAG_MIN_SCORE"
DROP_MARGIN = "margen (RAG_SCORE_MARGIN)"
DROP_TOP_K = "RAG_TOP_K"
DROP_MAX_TOKENS = "RAG_MAX_TOKENS"


async def _correction(hit: SearchHit, feedback: FeedbackRepository) -> str | None:
    """The correction's current text, or None if it was deleted, changed or is no longer a 👎
    with a correction (the index may lag behind the database)."""
    try:
        message_id = int(hit.path)
    except ValueError:
        return None
    rating = await feedback.get_by_message(message_id)
    if (
        rating is None
        or rating.rating != -1
        or not rating.correction
        or rating.updated_at.isoformat() != hit.source_version
    ):
        return None
    return correction_text(rating)


class RagSearch(Protocol):
    """What a search needs: the backend's RagRuntime or the battery's read of the index."""

    index: VectorIndex
    embedder: Embedder
    lexical: LexicalReader | None
    # The local sources' index: only used with level "local" (never opened otherwise).
    lexical_local: LexicalReader | None


@dataclass
class Candidate:
    """A fragment considered for a message, with the reason it is sent or not.

    Attributes:
        source: Source name.
        fragment_id: Its id in the source.
        path: Relative path of its file.
        heading: Heading path.
        score: Cosine similarity with the message (None if it isn't in the semantic index).
        semantic_rank: Position in the semantic list (1-based), or None.
        lexical_rank: Position in the lexical list (1-based), or None. The corrections have
            their own lexical list, so their rank is within it.
        rrf: Fused score, ``sum(1 / (RRF_K + rank))``.
        anchors: Anchors of the request its heading or text contains.
        dropped: Filter that leaves it out, or None if it is sent.
        n: Number of the fragment it goes in (several when sections are merged), or None.
    """

    source: str
    fragment_id: str
    path: str
    heading: str
    score: float | None = None
    semantic_rank: int | None = None
    lexical_rank: int | None = None
    rrf: float = 0.0
    anchors: frozenset[str] = frozenset()
    dropped: str | None = None
    n: int | None = None
    hit: SearchHit | None = field(default=None, repr=False)
    visibility: str = "local"
    body: str = field(default="", repr=False)


@dataclass
class RetrievalTrace:
    """Everything a search decided, for ``rag-search``; ``retrieve`` keeps only ``chunks``.

    Attributes:
        pasted_ratio: Share of pasted content in the message.
        pasted_floor: Whether the message got nothing for being mostly pasted content.
        lexical: "on", "off" (RAG_LEXICAL=false or no reader) or "no disponible" (failed).
        anchors: Anchors of the request (only shown by rag-search, never logged).
        anchors_found: Whether any anchor appears in the allowed sources (None: no filter).
        candidates: Every candidate, in RRF order.
        chunks: The fragments to send, numbered from 1.
    """

    pasted_ratio: float = 0.0
    pasted_floor: bool = False
    lexical: str = "off"
    anchors: frozenset[str] = frozenset()
    anchors_found: bool | None = None
    candidates: list[Candidate] = field(default_factory=list)
    chunks: list[RagChunk] = field(default_factory=list)


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return sum(x * y for x, y in zip(a, b, strict=False)) / norm if norm else 0.0


def _ordinal(fragment_id: str) -> int:
    """Position of a fragment in its file (ids are ``<path>#<n>``)."""
    _, _, tail = fragment_id.rpartition("#")
    return int(tail) if tail.isdigit() else 0


async def _lexical_search(
    lexical: LexicalReader,
    names: list[str],
    rag: RagSearch,
    query: LexicalQuery,
    limit: int,
) -> tuple[list[tuple[str, LexicalHit]], bool | None]:
    """Lexical hits of the request in the sources `names` of an index, best first, and whether
    any anchor appears in them (None if no source could be searched).

    A source whose lexical part was built at another commit than its vectors is skipped: it is
    searched only semantically until rag-index (spec "Índice léxico").
    """
    if not names:
        return [], None
    chroma = {s.source: s for s in await rag.index.sources()}
    versions = await lexical.versions()
    searchable = [
        name
        for name in names
        if name in chroma
        and name in versions
        and versions[name] == chroma[name].source_version
        and chroma[name].embed_model == rag.embedder.model
    ]
    if not searchable:
        return [], None
    terms = fts_match_expression(query.terms)
    anchor_expr = fts_match_expression(sorted(query.anchors))
    hits: list[tuple[str, LexicalHit]] = []
    found = False
    for name in searchable:
        if terms is not None:
            hits.extend((name, hit) for hit in await lexical.search(name, terms, limit))
        if anchor_expr is not None and not found:
            found = bool(await lexical.search(name, anchor_expr, 1))
    hits.sort(key=lambda item: item[1].bm25)  # lower is better
    return hits[:limit], found


async def _lexical_searches(
    rag: RagSearch, settings: Settings, query: LexicalQuery, limit: int, level: str
) -> tuple[list[tuple[str, LexicalHit]], bool | None]:
    """The search in the public index and, only with level "local", in the local one. One that
    fails doesn't take the other down."""
    indexes = [("public", rag.lexical)]
    if allowed("local", level):
        indexes.append(("local", rag.lexical_local))
    hits: list[tuple[str, LexicalHit]] = []
    found: bool | None = None
    for visibility, lexical in indexes:
        names = [s.name for s in settings.rag_source_list if s.visibility == visibility]
        if lexical is None or not names:
            continue
        try:
            some, anchored = await _lexical_search(lexical, names, rag, query, limit)
        except Exception as exc:  # LexicalIndexError or anything else: semantic only
            # Only the error's type: the terms are the user's message.
            logger.warning(
                "RAG: %s lexical search unavailable, semantic only (%s)",
                visibility,
                type(exc).__name__,
            )
            continue
        hits.extend(some)
        if anchored is not None:
            found = bool(found) or anchored
    hits.sort(key=lambda item: item[1].bm25)
    return hits[:limit], found


async def _lexical_corrections(
    feedback: FeedbackRepository, settings: Settings, query: LexicalQuery, limit: int
) -> list[str]:
    """Ids of the corrections that share terms with the request, best first. A failing
    repository gives nothing (the search goes on)."""
    global _over_max_logged
    maximum = settings.rag_corrections_lexical_max
    try:
        recent = await feedback.recent_corrections(maximum, MAX_QUESTION_CHARS)
    except Exception as exc:
        logger.warning(
            "RAG: corrections unavailable for the lexical search (%s)", type(exc).__name__
        )
        return []
    if recent.over_limit and not _over_max_logged:
        _over_max_logged = True
        # Only the number: never the corrections' text.
        logger.info(
            "RAG: more than %d corrections, only the newest are also searched by text "
            "(RAG_CORRECTIONS_LEXICAL_MAX)",
            maximum,
        )
    # Up to 2000 corrections to tokenize: off the event loop.
    matched = await asyncio.to_thread(match_corrections, recent.items, query, limit)
    return [str(c.message_id) for c in matched]


async def trace_retrieval(
    rag: RagSearch,
    query: str,
    settings: Settings,
    feedback: FeedbackRepository | None,
    *,
    level: Visibility,
) -> RetrievalTrace:
    """Run the hybrid search and record every decision (``retrieve`` and ``rag-search``).

    Args:
        rag: The index, the embedder and the lexical reader (None: semantic only).
        query: The user's message.
        settings: Configuration (sources, thresholds, limits).
        feedback: Ratings repository, to check and read the corrections (None: no corrections).
        level: The most restrictive visibility the model may see (``allowed``).

    Returns:
        The trace, with the fragments to send.

    Raises:
        Exception: Whatever the embedder or the semantic index raise (``retrieve`` catches it).
            A failing lexical search never raises: it goes on semantic only.
    """
    trace = RetrievalTrace()
    sources = [s.name for s in settings.rag_source_list if allowed(s.visibility, level)]
    with_corrections = allowed("private", level) and feedback is not None
    if with_corrections:
        sources.append(CORRECTIONS_SOURCE)
    message = query.strip()
    text = message[:MAX_QUERY_CHARS]
    if not sources or not text:
        return trace
    parts = split_message(message)
    trace.pasted_ratio = parts.pasted_ratio
    if parts.pasted_ratio > settings.rag_pasted_max_ratio:
        trace.pasted_floor = True
        return trace

    limit = settings.rag_top_k * _OVERFETCH
    # The message goes to the embedder too: what is written to a local model stays local.
    embedder = LocalOnlyEmbedder(settings, rag.embedder) if level == "local" else rag.embedder
    try:
        vector = await embedder.embed_query(text)
    except RemoteEmbedderError:
        logger.warning("RAG: no search for a local model, RAG_EMBED_MODEL isn't local")
        return trace
    # The index holds the corrections of every user. Searching only these ones, those of the others
    # don't even take a place in the results.
    own = (
        {CORRECTIONS_SOURCE: [str(i) for i in await feedback.correction_ids()]}
        if (with_corrections and feedback is not None)
        else None
    )
    semantic = await rag.index.search(
        sources, rag.embedder.model, vector, limit=limit, only_paths=own
    )

    lexical_query = parse_query(parts.request)
    trace.anchors = lexical_query.anchors
    lexical_hits: list[tuple[str, LexicalHit]] = []
    lexical_found: bool | None = None
    if settings.rag_lexical and (rag.lexical or rag.lexical_local):
        lexical_hits, lexical_found = await _lexical_searches(
            rag, settings, lexical_query, limit, level
        )
        trace.lexical = "on" if lexical_found is not None else "no disponible"
        # What contains a code goes first: common words in the same request ("guía", "OWASP")
        # could fill the limit before its page.
        codes = tuple(term for term in lexical_query.terms if is_code(term))
        if codes and lexical_found:
            exact, _ = await _lexical_searches(
                rag, settings, LexicalQuery(codes, frozenset(codes)), limit, level
            )
            seen = {(source, hit.fragment_id) for source, hit in exact}
            rest = [item for item in lexical_hits if (item[0], item[1].fragment_id) not in seen]
            lexical_hits = [*exact, *rest][:limit]
    # Corrections by text: only when private sources may go; otherwise not even read.
    correction_ids: list[str] = []
    if (
        with_corrections
        and feedback is not None
        and settings.rag_lexical
        and settings.rag_corrections_lexical_max > 0
    ):
        correction_ids = await _lexical_corrections(feedback, settings, lexical_query, limit)

    candidates: dict[tuple[str, str], Candidate] = {}
    for rank, hit in enumerate(semantic, 1):
        candidates[(hit.source, hit.fragment_id)] = Candidate(
            hit.source,
            hit.fragment_id,
            hit.path,
            hit.heading,
            score=hit.score,
            semantic_rank=rank,
            rrf=1 / (RRF_K + rank),
            hit=hit,
        )
    lexical_only: dict[str, list[str]] = {}
    for rank, (source, lexical_hit) in enumerate(lexical_hits, 1):
        key = (source, lexical_hit.fragment_id)
        candidate = candidates.get(key)
        if candidate is None:
            candidate = candidates[key] = Candidate(
                source, lexical_hit.fragment_id, lexical_hit.path, lexical_hit.heading
            )
            lexical_only.setdefault(source, []).append(lexical_hit.fragment_id)
        candidate.lexical_rank = rank
        candidate.rrf += 1 / (RRF_K + rank)
    # Its own list (and ranks); its candidates still need their vector from Chroma, so one not
    # synced yet is dropped as missing, like any fragment absent from the semantic index.
    for rank, correction_id in enumerate(correction_ids, 1):
        key = (CORRECTIONS_SOURCE, correction_id)
        candidate = candidates.get(key)
        if candidate is None:
            candidate = candidates[key] = Candidate(
                CORRECTIONS_SOURCE, correction_id, correction_id, ""
            )
            lexical_only.setdefault(CORRECTIONS_SOURCE, []).append(correction_id)
        candidate.lexical_rank = rank
        candidate.rrf += 1 / (RRF_K + rank)
    for source, ids in lexical_only.items():
        for stored in await rag.index.fragments(source, rag.embedder.model, ids):
            candidate = candidates[(source, stored.id)]
            candidate.score = _cosine(stored.vector, vector)
            candidate.hit = SearchHit(
                source=source,
                fragment_id=stored.id,
                text=stored.text,
                path=stored.path,
                heading=stored.heading,
                url=stored.url,
                visibility=stored.visibility,
                source_version=stored.source_version,
                score=candidate.score,
            )
    ordered = sorted(candidates.values(), key=lambda c: (-c.rrf, -(c.score or 0.0)))
    trace.candidates = ordered

    # Visibility and corrections: every candidate, the lexical-only ones too.
    effective = EffectiveVisibility(settings, feedback)
    alive: list[Candidate] = []
    for candidate in ordered:
        hit = candidate.hit
        if hit is None:
            candidate.dropped = DROP_MISSING
            continue
        if hit.source == CORRECTIONS_SOURCE:
            candidate.visibility = await effective.correction(hit.path)
        else:
            candidate.visibility = effective.source(hit.source, hit.visibility)
        if not allowed(candidate.visibility, level):
            candidate.dropped = DROP_PRIVATE
            continue
        body = hit.text
        if hit.source == CORRECTIONS_SOURCE:
            body = (await _correction(hit, feedback) if feedback else None) or ""
        if not body.strip():
            candidate.dropped = DROP_EMPTY
            continue
        candidate.body = body
        candidate.anchors = anchors_in(f"{hit.heading}\n{body}", lexical_query.anchors)
        alive.append(candidate)

    # Anchors: only with a working lexical search (RAG_LEXICAL=false is the old behaviour).
    if lexical_query.anchors and lexical_found is not None:
        # Allowed sources only: a correction counts only once checked by _correction (it is in
        # `alive` only with private sources allowed and its current, synced text).
        found = lexical_found or any(c.anchors for c in alive)
        trace.anchors_found = found
        kept: list[Candidate] = []
        for candidate in alive:
            strong = (candidate.score or 0.0) >= settings.rag_strong_score
            if strong or (found and candidate.anchors):
                kept.append(candidate)
            else:
                candidate.dropped = DROP_ANCHORS if found else DROP_NO_ANCHOR_MATCH
        alive = kept

    best = max((c.score or 0.0 for c in alive), default=0.0)
    kept = []
    for candidate in alive:
        score = candidate.score or 0.0
        # The embeddings model doesn't know what a code means: a fragment with the exact one
        # asked for is right however low its similarity is.
        if any(is_code(anchor) for anchor in candidate.anchors):
            kept.append(candidate)
        elif score < settings.rag_min_score:
            candidate.dropped = DROP_MIN_SCORE
        elif score < best - settings.rag_score_margin:
            candidate.dropped = DROP_MARGIN
        else:
            kept.append(candidate)

    # One entry per section: same source, visibility, path and heading, in file order.
    sections: dict[tuple[str, str, str, str], list[Candidate]] = {}
    for candidate in kept:
        key = (candidate.source, candidate.visibility, candidate.path, candidate.heading)
        sections.setdefault(key, []).append(candidate)

    spent = 0
    for members in sections.values():  # in RRF order of their best member
        if len(trace.chunks) >= settings.rag_top_k:
            for candidate in members:
                candidate.dropped = DROP_TOP_K
            continue
        in_file = sorted(members, key=lambda c: _ordinal(c.fragment_id))
        body = "\n\n".join(c.body.strip() for c in in_file)
        cost = text_tokens(body) + FRAGMENT_OVERHEAD_TOKENS
        if spent + cost > settings.rag_max_tokens:
            for candidate in members:
                candidate.dropped = DROP_MAX_TOKENS  # a shorter, less relevant one may fit
            continue
        first = members[0]
        hit = first.hit
        if hit is None:  # never: candidates without a hit were dropped above
            continue
        spent += cost
        n = len(trace.chunks) + 1
        for candidate in members:
            candidate.n = n
        trace.chunks.append(
            RagChunk(
                n=n,
                source=first.source,
                visibility=first.visibility,
                path=first.path,
                heading="Tu corrección" if first.source == CORRECTIONS_SOURCE else first.heading,
                url=hit.url if first.visibility == "public" else "",
                score=max(c.score or 0.0 for c in members),
                source_version=hit.source_version,
                text=body,
            )
        )
    return trace


async def retrieve(
    rag: RagSearch,
    query: str,
    settings: Settings,
    feedback: FeedbackRepository | None,
    *,
    level: Visibility,
) -> list[RagChunk]:
    """The fragments to send with a message, most relevant first and numbered from 1.

    Args:
        rag: The index, the embedder and the lexical reader (the backend's RAG runtime).
        query: The user's message.
        settings: Configuration (sources, thresholds, limits).
        feedback: Ratings repository, to check and read the corrections (None: no corrections).
        level: What the model may see: local (a local model), private (a cloud one with the
            switch on) or public.

    Returns:
        The fragments, with their text; empty if none passes or anything fails.
    """
    try:
        return (await trace_retrieval(rag, query, settings, feedback, level=level)).chunks
    except AppError as exc:
        logger.warning("RAG: no fragments for this message (%s)", exc.message)
    except Exception as exc:  # the chat never breaks because of the RAG
        logger.warning("RAG: no fragments for this message (%s)", type(exc).__name__)
    return []
