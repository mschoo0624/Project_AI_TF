"""검색 점검: 질문마다 꼭 LLM에 전달돼야 하는 항이 검색되는지 확인한다 (LLM은 부르지 않는다).

    python -m scripts.check_retrieval
"""
from __future__ import annotations

from legalrag.config import Config
from legalrag.prompts import format_context
from legalrag.retriever import Retriever

# (질문, 법령명, 조, 항)
CASES = [
    ("예비군 훈련은 1년에 최대 며칠까지 받을 수 있나요?", "예비군법", "제6조", "제1항"),
    ("예비군 편성 대상 나이는 몇 살까지인가요?", "예비군 교육훈련 훈령", "제8조", "전문"),  # ①항이 "전문"으로 나뉜다
    ("예비군 훈련에 정당한 사유 없이 불참하면 어떤 처벌을 받나요?", "예비군법", "제15조", "제9항"),
    ("훈련 연기 신청은 언제까지 어떻게 해야 하나요?", "예비군 교육훈련 훈령", "제24조", "제2항"),
    ("동원훈련이 보류되는 대상은 누구인가요?", "예비군법 시행규칙", "제17조", "제2항"),
    ("훈련 중 다치면 보상받을 수 있나요?", "예비군법", "제8조의2", "제1항"),
    ("직장에서 예비군 훈련 갔다고 불이익을 주면 어떻게 되나요?", "예비군법", "제15조", "제8항"),
    ("예비군 훈련 소집통지서는 훈련 며칠 전까지 받아야 하나요?", "예비군법 시행령", "제16조", "제1항"),
]


def delivered(hit, label: str) -> bool:
    return any(c.is_whole or c.label == label or c.label.startswith(label + " ") for c in hit.chunks)


def main() -> None:
    retriever = Retriever(Config())
    passed = total_chars = 0
    for question, law, article, label in CASES:
        hits = retriever.search(question)
        ok = any(h.article.law_name == law and h.article.article_no == article and delivered(h, label) for h in hits)
        chars = len(format_context(hits))
        passed += ok
        total_chars += chars
        print(f"{'OK  ' if ok else 'MISS'} {chars:5d}자  {law} {article}{label}  <- {question}")
    print(f"통과 {passed}/{len(CASES)}, 조문 평균 {total_chars // len(CASES)}자")


if __name__ == "__main__":
    main()
