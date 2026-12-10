from legalrag.store import clean_text
from legalrag.tokenizer import tokenize

def test_tokenizer_and_clean():
    toks = tokenize("예비군대원은 훈련비를 받는다")
    assert "예비군대원" in toks and "훈련비" in toks and "훈련" in toks
    assert tokenize("제6조의2") == ["제6조의2"]
    assert clean_text("목적으로 한다. <개정 2016. 5. 29.>\n[전문개정 2010. 1. 25.]").strip() == "목적으로 한다."

