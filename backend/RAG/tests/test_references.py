from legalrag.references import extract_references, find_article_mentions

def test_references():
    refs = extract_references(
        "「예비군법」(이하 “법”이라 한다) 제3조의2제1항, 영 제5조제6항 및 「병역법」 제21조 및 제25조, 같은 법 시행령 제32조",
        self_law="예비군법 시행규칙",
    )
    assert refs == [
        {"law": "예비군법", "article": "제3조의2"},
        {"law": "예비군법 시행령", "article": "제5조"},
        {"law": "병역법", "article": "제21조"},
        {"law": "병역법", "article": "제25조"},
        {"law": "병역법 시행령", "article": "제32조"},
    ]


def test_article_mentions():
    laws = ["예비군법", "예비군법 시행령", "예비군법 시행규칙"]
    assert find_article_mentions("예비군법 시행령 제14조 알려줘", laws) == [{"law": "예비군법 시행령", "article": "제14조"}]
    assert find_article_mentions("「예비군법」 제6조의2", laws) == [{"law": "예비군법", "article": "제6조의2"}]
    assert find_article_mentions("제10조 내용", laws) == [{"law": None, "article": "제10조"}]

