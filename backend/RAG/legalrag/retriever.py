"""
Hybrid retriever for the 예비군 statutes.

search(question) does:
  1. Dense search   : embed the question, cosine similarity with every article vector
  2. Keyword search : BM25 over Korean tokens (see tokenizer.py)
  3. Fusion         : weighted Reciprocal Rank Fusion of the two ranked lists
  4. Exact mentions : "시행령 제10조" in the question -> that article is always included
  5. (optional) cross-encoder rerank of the top candidates
  6. Reference expansion : add articles the top hits cite / are cited by
                           (e.g. 예비군법 제6조 <-> 시행령 "법 제6조에 따라 ...")
  7. Versions       : superseded versions are dropped; if a law has a version that is not
                      in force yet (시행 예정) it is kept only when its text actually differs.
"""
from __future__ import annotations

import datetime as dt
from heapq import nlargest
from dataclasses import dataclass, field
from functools import lru_cache
from types import MappingProxyType
from typing import Dict, List, Mapping, NamedTuple, Optional, Tuple

import numpy as np
from rank_bm25 import BM25Okapi

from .chunker import Chunk, build_chunks
from .config import Config
from .parser import Article
from .references import extract_references, find_article_mentions
from .store import chunk_search_text, clean_text, load_articles, load_embedding_model, load_embeddings
from .tokenizer import tokenize
from .utils import get_logger

logger = get_logger(__name__)

CURRENT, UPCOMING, SUPERSEDED = "현행", "시행 예정", "종전"
PENALTY_TITLES = ("벌칙", "과태료")


def _rank_passages(indices, scores, limit, *, positive_only=False):
    """Select only the requested candidates, preserving original order on ties."""
    candidates = (i for i in indices if scores[i] > 0) if positive_only else indices
    return nlargest(limit, candidates, key=lambda i: scores[i])


def _law_rank(law_type: str) -> int:
    """Lower = higher authority. Python's sort is stable, so relevance order is kept inside one level."""
    if "훈령" in law_type or "예규" in law_type:
        return 3
    if "법률" in law_type:
        return 0
    if "대통령령" in law_type:
        return 1
    return 2   # 부령 (시행규칙 등)


class _VersionIndex(NamedTuple):
    status: tuple[str, ...]
    cited_by: Mapping[int, tuple[int, ...]]


@dataclass
class Hit:
    article: Article
    score: float
    status: str                     # 현행 / 시행 예정
    via: str = "검색"                # 검색 / 조문 지정 / 참조
    detail: Dict[str, float] = field(default_factory=dict)
    chunks: List[Chunk] = field(default_factory=list)   # selected passages (항), in article order

    def passage_text(self) -> str:
        """Text of the selected passages only; '(중략)' / '(이하 생략)' mark what was left out."""
        cs = sorted(self.chunks, key=lambda c: c.order)
        if not cs:
            return self.article.text
        if cs[0].is_whole:
            return cs[0].text
        out: List[str] = []
        prev = -1
        for c in cs:
            if c.order != prev + 1:
                out.append("(중략)")
            out.append(c.text)
            prev = c.order
        if prev + 1 < cs[0].total:
            out.append("(이하 생략)")
        return "\n".join(out)

    def to_dict(self) -> Dict:
        a = self.article
        return {
            "id": a.id,
            "title": a.display_name,
            "law_name": a.law_name,
            "law_type": a.law_type,
            "promulgation_no": a.promulgation_no,
            "effective_date": a.effective_date,
            "status": self.status,
            "chapter": a.chapter,
            "article_no": a.article_no,
            "text": self.passage_text(),
            "passages": [c.label for c in self.chunks if c.label],
            "score": round(self.score, 4),
            "via": self.via,
            "detail": {k: round(v, 4) for k, v in self.detail.items()},
        }


class Retriever:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.articles = load_articles(cfg.processed_file)
        self.index_of = {article.id: i for i, article in enumerate(self.articles)}
        self.cleaned_text = {article.id: clean_text(article.text) for article in self.articles}
        self.chunks = build_chunks(self.articles)
        self.chunk_article = np.array([c.article_idx for c in self.chunks], dtype=int)
        self.chunks_of: Dict[int, List[int]] = {}
        for ci, c in enumerate(self.chunks):
            self.chunks_of.setdefault(c.article_idx, []).append(ci)
        # (법령명, 제N조) -> 그 조문을 인용하는 벌칙ㆍ과태료 항
        self.penalties_for: Dict[Tuple[str, str], List[int]] = {}
        for ci, c in enumerate(self.chunks):
            a = self.articles[c.article_idx]
            if a.is_addendum or a.article_title not in PENALTY_TITLES:
                continue
            for ref in extract_references(c.text, a.law_name, a.article_no):
                self.penalties_for.setdefault((ref["law"], ref["article"]), []).append(ci)
        self.embeddings = load_embeddings(cfg, self.articles, self.chunks)
        logger.info("Loading embedding model %s ...", cfg.embedding_model)
        self.model = load_embedding_model(cfg.embedding_model)
        self.bm25 = BM25Okapi([
            tokenize(chunk_search_text(self.articles[c.article_idx], c.label, c.text)) for c in self.chunks
        ])
        self.by_key: Dict[Tuple[str, str, bool], List[int]] = {}
        for i, a in enumerate(self.articles):
            self.by_key.setdefault((a.law_name, a.article_no, a.is_addendum), []).append(i)
        self.law_names = sorted({a.law_name for a in self.articles})
        # A search keeps one immutable version index even if the calendar changes mid-request.
        self._versions = lru_cache(maxsize=2)(self._version_index)
        self.reranker = None
        if cfg.enable_rerank:
            from sentence_transformers import CrossEncoder

            logger.info("Loading reranker %s ...", cfg.rerank_model)
            self.reranker = CrossEncoder(cfg.rerank_model)
        logger.info("Retriever ready: %d articles (%d passages) from %d laws",
                    len(self.articles), len(self.chunks), len(self.law_names))

    # ------------------------------------------------------------------ versions
    def reference_date(self) -> str:
        return self.cfg.reference_date or dt.date.today().isoformat()

    def _version_status(self, today: str) -> tuple[str, ...]:
        """For each law: newest version already in force = 현행, later ones = 시행 예정, older = 종전."""
        versions: Dict[str, set] = {}
        for a in self.articles:
            versions.setdefault(a.law_name, set()).add((a.effective_date, a.promulgation_no))
        current: Dict[str, Tuple[str, str]] = {}
        for law, vs in versions.items():
            in_force = [v for v in vs if v[0] <= today]
            current[law] = max(in_force) if in_force else min(vs)
        out = []
        for a in self.articles:
            v = (a.effective_date, a.promulgation_no)
            cur = current[a.law_name]
            out.append(CURRENT if v == cur else (UPCOMING if v > cur else SUPERSEDED))
        return tuple(out)

    def _resolve(self, law: Optional[str], article_no: str, status: tuple[str, ...],
                 prefer_version: Optional[str] = None) -> List[int]:
        """Article indices for (law, 제N조), current (and upcoming) versions only."""
        laws = [law] if law else self.law_names
        idx = [i for name in laws for i in self.by_key.get((name, article_no, False), [])
               if status[i] != SUPERSEDED]
        if prefer_version:
            # a reference inside one version of a law points to that same version
            same = [i for i in idx if self.articles[i].promulgation_no == prefer_version]
            if same:
                return same
        return idx

    def _version_index(self, reference_date: str) -> _VersionIndex:
        status = self._version_status(reference_date)
        cited_by: Dict[int, List[int]] = {}
        for i, a in enumerate(self.articles):
            for ref in a.refs:
                prefer = a.promulgation_no if ref["law"] == a.law_name else None
                for j in self._resolve(ref["law"], ref["article"], status, prefer):
                    cited_by.setdefault(j, []).append(i)
        return _VersionIndex(status, MappingProxyType({key: tuple(value) for key, value in cited_by.items()}))

    # ------------------------------------------------------------------ search
    def _searchable(self, i: int, status: tuple[str, ...]) -> bool:
        a = self.articles[i]
        if status[i] == SUPERSEDED or a.is_deleted:
            return False
        return self.cfg.include_addenda or not a.is_addendum

    def _select(self, i: int, cscores: Dict[int, float], dense_c: np.ndarray, limit: int) -> List[Chunk]:
        """Pick the most relevant passages (항) of article i, returned in article order."""
        cis = self.chunks_of[i]
        if len(cis) == 1:
            return [self.chunks[cis[0]]]
        ranked = sorted(cis, key=lambda ci: (cscores.get(ci, 0.0), float(dense_c[ci])), reverse=True)
        best = ranked[0]
        chosen = [best]
        top_score = cscores.get(best, 0.0)
        for ci in ranked[1:limit]:
            if top_score > 0:
                # keep a passage only if its fused score is close enough to the article's best passage
                keep = cscores.get(ci, 0.0) >= self.cfg.passage_min_ratio * top_score
            else:
                # article came in via reference / mention: no fused score, compare dense similarity
                keep = dense_c[ci] >= dense_c[best] - self.cfg.passage_dense_margin
            if keep:
                chosen.append(ci)
        return [self.chunks[ci] for ci in sorted(chosen)]

    def search(self, question: str, top_k: Optional[int] = None) -> List[Hit]:
        cfg = self.cfg
        versions = self._versions(self.reference_date())
        top_k = top_k or cfg.top_k # 관련 조문 수
        n_cand = max(cfg.candidates, top_k) * 2   # candidates are passages, so take more of them
        per_art = max(1, cfg.passages_per_article)
        n_art = len(self.articles)

        # 1) dense : 질문과 각 항의 유사도
        q = self.model.encode([question], normalize_embeddings=True)[0]
        dense_c = self.embeddings @ q
        # 2) keyword : 각 항의 BM25 점수
        bm25_c = self.bm25.get_scores(tokenize(question))

        ok_art = {i for i in range(n_art) if self._searchable(i, versions.status)}
        ok = [ci for ci in range(len(self.chunks)) if self.chunks[ci].article_idx in ok_art]
        dense_rank = _rank_passages(ok, dense_c, n_cand)
        bm25_rank = _rank_passages(ok, bm25_c, n_cand, positive_only=True)

        # 3) weighted reciprocal rank fusion (passage level)
        fused: Dict[int, float] = {}
        for w, ranking in ((cfg.dense_weight, dense_rank), (cfg.bm25_weight, bm25_rank)):
            for r, ci in enumerate(ranking, start=1):
                fused[ci] = fused.get(ci, 0.0) + w / (cfg.rrf_k + r)
        max_possible = (cfg.dense_weight + cfg.bm25_weight) / (cfg.rrf_k + 1)
        cscores = {ci: sc / max_possible for ci, sc in fused.items()}  # 1.0 = ranked first by both

        # article-level view: an article scores as its best passage
        dense = np.full(n_art, -1.0)
        np.maximum.at(dense, self.chunk_article, dense_c)
        bm25 = np.zeros(n_art)
        np.maximum.at(bm25, self.chunk_article, bm25_c)
        scores: Dict[int, float] = {}
        for ci, sc in cscores.items():
            i = self.chunks[ci].article_idx
            scores[i] = max(scores.get(i, 0.0), sc)

        hits: Dict[int, Hit] = {}
        for i, sc in scores.items():
            hits[i] = Hit(self.articles[i], sc, versions.status[i], "검색",
                          {"dense": float(dense[i]), "bm25": float(bm25[i])},
                          self._select(i, cscores, dense_c, per_art))

        # 4) explicitly mentioned articles always come first (more passages: the user asked for it)
        for mention in find_article_mentions(question, self.law_names):
            for i in self._resolve(mention["law"], mention["article"], versions.status):
                hits[i] = Hit(self.articles[i], 1.0 + scores.get(i, 0.0), versions.status[i], "조문 지정",
                              {"dense": float(dense[i]), "bm25": float(bm25[i])},
                              self._select(i, cscores, dense_c, per_art * 2))

        ranked = sorted(hits.values(), key=lambda h: -h.score)

        # 5) optional cross-encoder rerank
        if self.reranker is not None:
            pinned = [h for h in ranked if h.via == "조문 지정"]
            pool = [h for h in ranked if h.via != "조문 지정"][: max(20, top_k * 3)]
            if pool:
                ce = self.reranker.predict([(question, chunk_search_text(h.article, "", h.passage_text())) for h in pool])
                ce = 1 / (1 + np.exp(-np.asarray(ce, dtype="float64")))  # sigmoid -> 0..1
                for h, s in zip(pool, ce):
                    h.detail["rerank"] = float(s)
                    h.score = 0.3 * h.score + 0.7 * float(s)
                pool.sort(key=lambda h: -h.score)
            ranked = pinned + pool

        ranked = self._drop_duplicate_versions(ranked, versions.status)
        top = ranked[:top_k]
        # 1위 조문이 짧으면 통째로: 고르지 않은 항에 답(예외ㆍ기한)이 있는 경우가 있다
        if top and len(top[0].article.text) <= cfg.whole_article_chars:
            top[0].chunks = [self.chunks[ci] for ci in self.chunks_of[self.index_of[top[0].article.id]]]
        found = list(top)

        # 6) reference expansion (법 <-> 시행령 <-> 시행규칙)
        if cfg.expand_references and cfg.max_reference_hits > 0:
            top += self._expand(top, scores, dense, cscores, dense_c, versions)
        if cfg.link_penalties:
            self._add_penalties(found, top, scores, versions.status)
        # 법령 위계 순서(법률 > 시행령 > 시행규칙 > 훈령)로 정렬: 작은 모델이 하위 규정을 근거로 삼는 것을 막는다
        return sorted(top, key=lambda h: _law_rank(h.article.law_type))

    def _add_penalties(self, found: List[Hit], top: List[Hit], scores: Dict[int, float],
                       status: tuple[str, ...]) -> None:
        """Add the penalty passages (벌칙ㆍ과태료 항) that cite an article the search found."""
        wanted: Dict[int, set] = {}
        for h in found:
            for ci in self.penalties_for.get((h.article.law_name, h.article.article_no), ()):
                i = self.chunks[ci].article_idx
                if self._searchable(i, status):
                    wanted.setdefault(i, set()).add(ci)
        by_id = {h.article.id: h for h in top}
        for i, cis in wanted.items():
            hit = by_id.get(self.articles[i].id)
            if hit is None:
                hit = Hit(self.articles[i], scores.get(i, 0.0), status[i], "벌칙")
                if not self._drop_duplicate_versions([hit], status):
                    continue
                top.append(hit)
            have = {c.order for c in hit.chunks}
            extra = [self.chunks[ci] for ci in cis if self.chunks[ci].order not in have]
            hit.chunks = sorted(hit.chunks + extra, key=lambda c: c.order)

    def _drop_duplicate_versions(self, ranked: List[Hit], status: tuple[str, ...]) -> List[Hit]:
        """Keep an upcoming version only if its text differs from the current one."""
        current_text = {}
        for h in ranked:
            if h.status == CURRENT:
                a = h.article
                current_text[(a.law_name, a.article_no, a.is_addendum)] = self.cleaned_text[a.id]
        out = []
        for h in ranked:
            a = h.article
            if h.status == UPCOMING:
                key = (a.law_name, a.article_no, a.is_addendum)
                if a.is_addendum:
                    pass  # addenda of different versions are different texts anyway
                elif key in current_text and current_text[key] == self.cleaned_text[a.id]:
                    continue
                elif key not in current_text:
                    cur_idx = [i for i in self.by_key.get(key, []) if status[i] == CURRENT]
                    if cur_idx and self.cleaned_text[self.articles[cur_idx[0]].id] == self.cleaned_text[a.id]:
                        continue
            out.append(h)
        return out

    def _expand(self, top: List[Hit], scores: Dict[int, float], dense: np.ndarray,
                cscores: Dict[int, float], dense_c: np.ndarray, versions: _VersionIndex) -> List[Hit]:
        have = {h.article.id for h in top}
        cand: Dict[int, float] = {}
        for h in top:
            src = self.index_of[h.article.id]
            linked = []
            for ref in h.article.refs:  # articles this hit cites
                prefer = h.article.promulgation_no if ref["law"] == h.article.law_name else None
                linked += self._resolve(ref["law"], ref["article"], versions.status, prefer)
            linked += versions.cited_by.get(src, ())  # articles citing this hit
            for j in linked:
                if self.articles[j].id in have or not self._searchable(j, versions.status):
                    continue
                # prefer linked articles that are also relevant to the question
                cand[j] = max(cand.get(j, 0.0), float(dense[j]) + scores.get(j, 0.0))
        best = sorted(cand, key=lambda j: -cand[j])
        out = []
        for j in best:
            hit = Hit(self.articles[j], scores.get(j, 0.0), versions.status[j], "참조", {"dense": float(dense[j])},
                      self._select(j, cscores, dense_c, max(1, self.cfg.passages_per_article)))
            if self._drop_duplicate_versions([hit], versions.status):
                out.append(hit)
            if len(out) >= self.cfg.max_reference_hits:
                break
        return out
