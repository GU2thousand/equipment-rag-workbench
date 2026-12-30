import pytest
from rag_app.core.models import Locator
from rag_app.core.tables import Layout

HEADERS = ("事项", "条件", "材料")
NOTE = "注：仅工作日接听。"


def tables(first, second):
    layout = Layout()
    edges = (0.1, 0.4, 0.6, 0.9)
    layout.table([HEADERS, first], Locator(page_number=1), title="表9 登记指南", positions=edges)
    layout.table(second, Locator(page_number=2), title="表9 登记指南（续）", positions=edges)
    layout.text(NOTE, Locator(page_number=2))
    return layout.finish()


@pytest.mark.parametrize(("prior", "labels", "detail"), [
    (("首次申请", "材料齐全", "申领表单"), ("办理窗口", "值班人员", "联系电话"), ("民政一窗", "王老师", "01234567890")),
    (("初次登记", "资料完整", "申请表单"), ("咨询时段", "值班班次", "接待专员"), ("工作日内", "早间轮班", "咨询小组")),
    (("新办", "在籍", "户口本"), ("科室", "岗位", "接待组"), ("总务", "向导", "中心站")),
    (("东区窗口", "周一下午", "蓝色小组"), ("办理窗口", "咨询时段", "业务专线"), ("西区大厅", "周六下午", "0098323")),
    (("东区窗口", "周一上午", "蓝色小组"), ("办理窗口", "咨询时段", "业务专线"), ("西区大厅", "周三上午", "西区热线")),
    (("街道机构", "单位审核", "资料清单"), ("受理机构", "登记类型", "办理对象"), ("东部机构", "个人登记", "外地居民")),
    (("本地申请", "资料齐全", "审核表单"), ("委托申请", "接待时段", "值班号码"), ("居民代理", "夜间值班", "分部总机")),
    (("普通申领", "资料齐全", "审核表单"), ("服务时间", "派驻专员", "登记清单"), ("代理申领", "北区分局", "汇总表单")),
])
def test_replaced_text_columns_isolate_rows_and_notes(prior, labels, detail):
    blocks = tables(prior, [labels, detail])
    assert [b.cells for b in blocks if b.kind == "table_header"] == [HEADERS, labels]
    old, new = [b for b in blocks if b.kind == "table_row"]
    assert (old.cells, old.headers, old.footnotes) == (prior, HEADERS, ())
    assert (new.cells, new.headers, new.footnotes) == (detail, labels, (NOTE,))
    assert old.locator.page_range == (1, 1) and new.locator.page_range == (2, 2)
    assert old.locator.table_id != new.locator.table_id == blocks[-1].locator.table_id


def test_unrelated_header_only_page_cannot_borrow_a_record_type():
    labels = ("通行地段", "值守班次", "紧急联络")
    blocks = tables(("首次申请", "资料齐全", "申领表单"), [labels])
    assert [(b.kind, b.cells) for b in blocks if b.locator.page_number == 2] == [
        ("table_header", labels), ("footnote", ()),
    ]
    assert not next(b for b in blocks if b.kind == "table_row").footnotes


@pytest.mark.parametrize(("prior", "following"), [
    (("本地换领", "原件损毁", "证件原件"), [("跨区换领", "信息变化", "变更书")]),
    (("普通报备", "在册", "委托书"), [("异地临时报备", "有效", "原件")]),
    (("初次登记", "审核通过", "受理回执"), [("申请补证", "证件遗失", "遗失声明"), ("变更登记", "信息有误", "变更说明")]),
    (("首次申领", "登记在册", "登记凭证"), [("延续申领", "即将到期", "原登记证"), ("异地补发", "证件遗失", "书面说明")]),
])
def test_headerless_text_rows_keep_their_cells_and_locations(prior, following):
    rows = [b for b in tables(prior, following) if b.kind == "table_row"]
    assert [r.cells for r in rows] == [prior, *following]
    assert [r.locator.page_number for r in rows] == [1] + [2] * len(following)
    assert len({r.locator.table_id for r in rows}) == 1
    assert all(r.headers == HEADERS and r.footnotes == (NOTE,) for r in rows)
    assert all(r.locator.page_range == (1, 2) for r in rows)


@pytest.mark.parametrize(("prior", "second", "last"), [
    ("（一）设立", "（二）变动", "（三）注销"),
    ("(9)受理", "(10)初审", "(11)公示"),
    ("九、初审", "十、终审", "十一、公布"),
    ("1.预约", "2.递交", "3.受理"),
])
def test_renumbered_steps_with_no_shared_content_survive_the_page_break(prior, second, last):
    data = [(prior, "已成年", "身份证件"), (second, "有效期满", "书面申请"), (last, "办结", "回执")]
    rows = [b for b in tables(data[0], data[1:]) if b.kind == "table_row"]
    assert [r.cells for r in rows] == data
    assert all(r.headers == HEADERS and r.footnotes == (NOTE,) for r in rows)
    assert [r.locator.page_number for r in rows] == [1, 2, 2]
    assert len({r.locator.table_id for r in rows}) == 1


@pytest.mark.parametrize("columns", [("承办", "户籍", "窗口"), ("开办", "原籍", "专线")])
def test_unrelated_column_names_do_not_merge_on_final_characters(columns):
    first = ("新办", "在籍", "户口原件")
    second = ("区档案馆", "农村居民", "街道一楼")
    rows = [b for b in tables(first, [columns, second]) if b.kind == "table_row"]
    assert [r.cells for r in rows] == [first, second]
    left, right = rows
    assert left.locator.table_id != right.locator.table_id
    assert not left.footnotes and right.headers == columns and right.footnotes == (NOTE,)


@pytest.mark.parametrize(("prior", "second", "last"), [
    ("（一）初审", "（三）初审", "（四）初审"),
    ("(4)登记", "5.登记", "6.登记"),
    ("十、登记", "十一、登记", "十三、登记"),
    ("1.5千米", "2.5千米", "3.5千米"),
])
def test_discontinuous_or_decimal_prefixes_are_not_ordinal_evidence(prior, second, last):
    blocks = tables((prior, "已成年", "身份证件"), [(second, "有效期满", "书面申请"), (last, "办结", "回执")])
    before, after = [b for b in blocks if b.kind == "table_row"]
    assert before.locator.table_id != after.locator.table_id
    assert not before.footnotes and after.footnotes == (NOTE,)
