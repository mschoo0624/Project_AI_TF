"""Ranking and calendar-version regressions without downloading or loading models."""
import datetime as dt

import numpy as np
import pytest

from legalrag import retriever
from legalrag.config import Config
from legalrag.parser import parse_law_text


@pytest.mark.parametrize('limit', [0, 1, 20, 1000, 2000])
@pytest.mark.parametrize('positive_only', [False, True])
def test_top_candidates_preserve_full_sort_results_and_ties(limit, positive_only):
    scores = np.random.default_rng(42).integers(-5, 5, 1000).astype(float)
    indices = list(range(len(scores)))
    expected = sorted(indices, key=lambda i: -scores[i])
    if positive_only:
        expected = [i for i in expected if scores[i] > 0]
    assert retriever._rank_passages(indices, scores, limit, positive_only=positive_only) == expected[:limit]


def fake_retriever(monkeypatch, *, reference_date=''):
    articles = []
    for effective, number, text in [('2026. 8. 28.', '21388', '기존 훈련'), ('2026. 12. 10.', '21770', '변경 훈련')]:
        articles.extend(parse_law_text(
            f'예비군법\n[시행 {effective}] [법률 제{number}호, 2026. 2. 27., 일부개정]\n'
            f'제6조(훈련) {text}에 관한 규정이다.\n제7조(참조) 제6조에 따른다.', 'synthetic'))
    monkeypatch.setattr(retriever, 'load_articles', lambda path: articles)
    monkeypatch.setattr(retriever, 'load_embeddings', lambda cfg, arts, chunks: np.ones((len(chunks), 2)))

    class Encoder:
        def encode(self, texts, **kwargs):
            return np.array([[1.0, 0.0]])

    monkeypatch.setattr(retriever, 'load_embedding_model', lambda name: Encoder())
    cfg = Config(reference_date=reference_date, enable_rerank=False, include_addenda=False, top_k=5)
    return retriever.Retriever(cfg)


def test_search_refreshes_versions_at_effective_date_and_keeps_request_snapshot(monkeypatch):
    class Clock(dt.date):
        current = dt.date(2026, 12, 9)

        @classmethod
        def today(cls):
            return cls.current

    monkeypatch.setattr(retriever.dt, 'date', Clock)
    engine = fake_retriever(monkeypatch)
    original_encode = engine.model.encode

    def cross_midnight(*args, **kwargs):
        Clock.current = dt.date(2026, 12, 10)
        return original_encode(*args, **kwargs)

    engine.model.encode = cross_midnight
    first = engine.search('예비군법 제6조')
    assert {(hit.article.promulgation_no, hit.status) for hit in first if hit.article.article_no == '제6조'} == {
        ('제21388호', retriever.CURRENT), ('제21770호', retriever.UPCOMING),
    }
    second = engine.search('예비군법 제6조')
    assert {(hit.article.promulgation_no, hit.status) for hit in second if hit.article.article_no == '제6조'} == {
        ('제21770호', retriever.CURRENT),
    }
    assert all(hit.article.promulgation_no != '제21388호' for hit in second)


def test_fixed_reference_date_and_cached_version_indexes_remain_stable(monkeypatch):
    engine = fake_retriever(monkeypatch, reference_date='2026-12-09')
    first = engine._versions('2026-12-09')
    engine._versions('2026-12-10')
    assert first is engine._versions('2026-12-09')
    assert first.status == (retriever.CURRENT, retriever.CURRENT, retriever.UPCOMING, retriever.UPCOMING)
    with pytest.raises(TypeError):
        first.cited_by[0] = ()
    monkeypatch.setattr(retriever, 'clean_text', lambda value: pytest.fail('Article normalization must not repeat per search'))
    hits = engine.search('예비군법 제6조')
    assert any(hit.status == retriever.UPCOMING for hit in hits)
    assert engine.reference_date() == '2026-12-09'


def passage_retriever(monkeypatch, **overrides):
    filler = '관한 세부 사항을 정한다. ' * 12
    text = ('예비군법\n[시행 2026. 1. 1.] [법률 제1호, 2025. 1. 1., 일부개정]\n'
            f'제10조(직장 보장) ① 휴무 {filler}\n② 처우 {filler}\n③ 기한 {filler}\n'
            f'제15조(벌칙) ① 제3조를 위반한 사람은 처벌한다. {filler}\n② 제10조를 위반한 사람은 벌금에 처한다. {filler}')
    articles = parse_law_text(text, 'synthetic')
    monkeypatch.setattr(retriever, 'load_articles', lambda path: articles)
    monkeypatch.setattr(retriever, 'load_embeddings', lambda cfg, arts, chunks: np.ones((len(chunks), 2)))

    class Encoder:
        def encode(self, texts, **kwargs):
            return np.array([[1.0, 0.0]])

    monkeypatch.setattr(retriever, 'load_embedding_model', lambda name: Encoder())
    cfg = Config(reference_date='2026-06-01', enable_rerank=False, include_addenda=False,
                 expand_references=False, top_k=1, passages_per_article=1, **overrides)
    return retriever.Retriever(cfg)


def labels(hits):
    return {hit.article.article_no: [c.label for c in hit.chunks] for hit in hits}


@pytest.mark.parametrize('limit, expected', [(2000, ['제1항', '제2항', '제3항']), (0, 1)])
def test_short_top_article_is_passed_whole(monkeypatch, limit, expected):
    engine = passage_retriever(monkeypatch, whole_article_chars=limit, link_penalties=False)
    got = labels(engine.search('예비군법 제10조'))['제10조']
    assert got == expected if isinstance(expected, list) else len(got) < 3


@pytest.mark.parametrize('enabled', [True, False])
def test_penalty_passage_citing_the_found_article_is_added(monkeypatch, enabled):
    engine = passage_retriever(monkeypatch, link_penalties=enabled)
    got = labels(engine.search('예비군법 제10조'))
    if enabled:
        assert '제2항' in got['제15조']
    else:
        assert list(got) == ['제10조']
