from rag_app.indexing import explicit_source


def test_explicit_slide_and_pdf_page_are_distinct():
    assert explicit_source("请按D26第5张幻灯片读图") == {
        "document": "D26", "locator": {"slide": 5},
    }
    assert explicit_source("查看 D10 第 2 页图2-A") == {
        "document": "D10", "locator": {"page_number": 2},
    }


def test_figure_number_is_not_an_inferred_page():
    assert explicit_source("D15图2-A的右端点是多少？") == {
        "document": "D15", "locator": {},
    }


def test_multiple_sources_and_unscoped_questions_keep_normal_retrieval():
    assert explicit_source("比较 D26 第5张与 D15 图2-A") is None
    assert explicit_source("D26 第5张和 D26 第7张有何差异？") is None
    assert explicit_source("X200额定功率是多少？") is None
