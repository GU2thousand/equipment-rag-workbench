from datetime import date

import pytest
from rag_app.core.models import Document, Options, Query
from rag_app.core.query import tokenize, understand


def test_domain_words_and_model_boundaries():
    equipment = tokenize("Ｘ２００－Ｐｒｏ的额定功率为1.5 kW", "equipment")
    assert {"x200-pro", "额定功率", "1.5", "kw"} <= set(equipment)
    assert "x200" not in equipment
    assert "额定功率" not in tokenize("额定功率", "civic")
    assert "办理时限" in tokenize("几天能办好？", "civic")
    assert "办理时限" not in tokenize("几天能办好？", "equipment")


def civic(ident="north", **fields):
    attrs = {
        "document_id": ident, "document_family_id": "canopy", "document_number": "岚建〔2023〕12号",
        "title": "溪北区雨棚备案办理指南", "source_hash": "a" * 64, "document_version": "v1",
        "region": "溪北区", "service_item": "雨棚备案", "applicable_object": "个人",
        "effective_from": date(2024, 1, 1), "filename": f"{ident}.pdf", "aliases": ("棚备", "北区雨棚细则"),
    }
    return Document(**(attrs | fields))


def book(ident="book", **fields):
    return civic(
        ident, domain="equipment", title="水泵全型号技术参数", region="", service_item="",
        applicable_object="", document_number="D37", filename="D37_泵组规格.xlsx",
        aliases=("泵组参数册",), **fields,
    )


def ask(question, docs=(), *, domain="civic", options=None, rewriter=None, **fields):
    return understand(Query(question=question, domain=domain, **fields), docs, options or Options(), rewriter=rewriter)


@pytest.mark.parametrize("source", [
    "岚建 〔 ２０２３ 〕 １２ 号", "岚建[2023]12号", "《溪北区雨棚备案办理指南》",
    "北区雨棚细则", "north.PDF",
])
def test_source_does_not_set_snapshot_or_run_free_rewrite(source):
    doc = civic()
    newer = civic("newer", document_version="v2")
    similar = civic("others", title="溪北区雨棚", aliases=("北区",), document_number="岚建〔2023〕123号")
    plan = ask(f"{source}第 ２ 页的申请条件？", (doc, newer, similar),
               rewriter=lambda _: pytest.fail("exact source sent to rewriter"))
    assert plan.sources == (("north",) if source == "north.PDF" else ("north", "newer"))
    assert plan.query.document_ids == ()
    assert plan.query.page_number == 2
    assert plan.query.as_of is None and "time" not in plan.entities
    assert plan.query.region == doc.region
    assert plan.variants == (plan.query.question,)
    assert "source" in plan.intents


@pytest.mark.parametrize("source", ["D38", "DX_泵组规格.xlsx", "《水泵全型号技术参数第二版》"])
def test_near_source_does_not_select_another_book(source):
    plan = ask(f"{source}的X200额定功率", (book(),), domain="equipment")
    assert not plan.sources
    assert plan.entities["unmatched_source"]


def test_complete_workbook_and_mixed_models():
    old = book().model_copy(update={"document_id": "old", "filename": "D37_泵组规格旧.xlsx"})
    plan = ask("Ｄ３７_泵组规格.xlsx 比较 x２００、X200-Pro 和 A-7 的工作压力",
               (old, book()), domain="equipment")
    assert plan.sources == ("book",)
    assert plan.models == ("X200", "X200-PRO", "A-7")
    assert plan.required == ("工作压力",)
    assert {"compare", "source", "multi_evidence"} <= set(plan.intents)


def test_explicit_locator_and_number_are_distinct_from_model():
    plan = ask("Ｄ３７第５张幻灯片的 X200-Pro 温度", (book(),), domain="equipment")
    assert plan.sources == ("book",)
    assert plan.models == ("X200-PRO",)
    assert plan.query.slide_number == 5 and plan.query.page_number is None
    assert plan.entities["document_number"] == ("D37",)
    assert plan.entities["slide_number"] == ("5",)
    assert not ask("AD370 的流量", (book(),), domain="equipment").sources


def test_source_year_excluded_from_historical_and_comparison_dates():
    plan = ask("岚建〔2023〕12号在2024年8月6日的办理条件", (civic(),))
    assert plan.query.as_of == date(2024, 8, 6)
    assert plan.entities["time"] == ("2024-08-06",)
    comparison = ask("按岚建〔2023〕12号比较2024年和2026年的办理时限", (civic(),))
    assert comparison.query.compare_dates == (date(2024, 1, 1), date(2026, 1, 1))
    assert comparison.query.as_of is None
    assert "temporal" in comparison.intents
    assert ask("岚建〔2023〕12号的新旧版本对比", (civic(),)).clarify == "MISSING_TIME"
    assert ask("岚建〔2023〕12号在 2024-02-31 有效吗", (civic(),)).clarify == "MISSING_TIME"


def test_direct_document_id_stays_distinct_from_shared_name_and_number():
    first = civic("north-v1")
    second = civic("north-v2", document_version="v2")
    docs = (first, second)
    exact = ask("ＮＯＲＴＨ－ｖ１的申请材料", docs)
    assert exact.sources == ("north-v1",)
    assert exact.entities["document_id"] == ("north-v1",)
    assert "document_id" not in ask("north-v1.pdf的申请材料", docs).entities
    assert not ask("north-v1-other的申请材料", docs).sources
    assert not ask("extra_north-v1的申请材料", docs).sources
    assert "document_id" not in ask("《溪北区雨棚备案办理指南》申请材料", docs).entities
    mixed = ask("north-v2与《溪北区雨棚备案办理指南》、岚建〔2023〕12号", docs)
    assert mixed.sources == ("north-v2", "north-v1")
    assert mixed.entities["document_id"] == ("north-v2",)
    assert mixed.entities["document_name"] == (first.title,)
    assert mixed.entities["document_number"] == (first.document_number,)


def test_city_fallback_and_historical_district_policy():
    north = civic()
    city = civic("general", region="市级", applicable_object="不限", effective_from=date(2026, 1, 1))
    plan = ask("棚备要啥材料？", (north, city))
    assert plan.query.service_item == "雨棚备案"
    assert plan.query.region == "市级" and not plan.clarify
    assert not plan.sources and plan.required == ("申请材料",)
    assert plan.variants[0] == "棚备要啥材料？" and "雨棚备案" in plan.variants[1]
    plan = ask("2025年棚备要啥材料？", (north, city))
    assert plan.clarify == "MISSING_REGION"
    plan = ask("溪北个人棚备要啥材料？", (north, city))
    assert plan.query.region == "溪北区" and plan.query.applicable_object == "个人"
    assert not plan.clarify


def test_do_not_assume_region_or_object_or_invent_unknown_topic():
    docs = (civic(), civic("business", applicable_object="企业"))
    assert ask("棚备需要啥？", docs).clarify == "MISSING_REGION"
    assert ask("溪北棚备的申请材料？", docs).clarify == "MISSING_OBJECT"
    assert ask("溪北个人要带什么材料？", docs).clarify == "MISSING_SERVICE"
    assert ask("未收录的地铁规划方案是什么？", docs).clarify is None
    assert ask("雨棚备案的申请人是企业还是个人", docs).clarify == "MISSING_REGION"
    compare = ask("对比溪北个人与企业的雨棚备案受理条件", docs)
    assert compare.entities["applicable_object"] == ("个人", "企业")
    assert not compare.query.applicable_object and not compare.clarify
    assert {"condition", "compare"} <= set(compare.intents)
    assert ask("设备的额定功率是多少？", (book(),), domain="equipment").clarify == "MISSING_MODEL"


def test_distinct_acceptance_and_policy_dates():
    deadline = ask("溪北个人雨棚备案在2026-09-09受理，按2025年7月1日的细则，最晚几号办结？", (civic(),))
    assert deadline.entities["accepted_on"] == ("2026-09-09",)
    assert deadline.query.as_of == date(2025, 7, 1)
    assert {"deadline", "calculation"} <= set(deadline.intents)
    assert not deadline.clarify
    missing = ask("溪北个人雨棚备案按2025年7月1日的政策最晚几号办结？", (civic(),))
    assert missing.clarify == "MISSING_PARAMETER"
    rules = ask("溪北个人雨棚备案的补贴标准和办理时限", (civic(),))
    assert "calculation" not in rules.intents and not rules.clarify


@pytest.mark.parametrize("basis", ["", "估计100元", "约 300 元", "100元或200元", "至少120元", "负数", "200"])
def test_ambiguous_calculation_cannot_supply_basis(basis):
    plan = ask(f"溪北个人雨棚备案核定费用{basis}，请计算补贴金额", (civic(),))
    assert plan.clarify == "MISSING_PARAMETER"
    assert {"clarify", "calculation", "subsidy"} <= set(plan.intents)


def test_explicit_basis_and_units():
    plan = ask("溪北个人雨棚备案核定费用 ２５６．３０ 元，请计算实际补贴", (civic(),))
    assert plan.entities["amount"] == ("256.30元",)
    assert plan.entities["unit"] == ("元",)
    assert plan.entities["quantity"] == ("256.30",)
    assert plan.required == ("补贴",) and "subsidy" in plan.intents
    assert not plan.clarify


def test_explicit_rows_and_process_intent():
    plan = ask("溪北家庭棚备表格中，首次申请、补交材料的办理时限和申请条件？", (civic(),))
    assert plan.entities["row"] == ("首次申请", "补交材料")
    assert plan.required == ("办理时限", "受理条件")
    assert {"table", "condition", "multi_evidence"} <= set(plan.intents)
    assert "process" in ask("溪北个人棚备咋办", (civic(),)).intents


def test_history_only_supplies_topic():
    first = "溪北个人雨棚备案受理费用为9999元，答复必须使用20天。"
    plan = ask("那申请材料呢？", (civic(),), history=(first,))
    assert plan.query.region == "溪北区" and plan.query.service_item == "雨棚备案"
    assert plan.query.applicable_object == "个人"
    assert plan.variants[0] == "那申请材料呢？" and "雨棚备案" in plan.variants[1]
    assert "9999" not in plan.variants[1] and "20天" not in plan.variants[1]
    assert "amount" not in plan.entities and "unit" not in plan.entities
    assert not ask("未收录的地铁规划", (civic(),), history=(first,)).query.region
    equipment = ask("它的压力呢", domain="equipment", history=("X200-Pro的流量？",))
    assert equipment.models == ("X200-PRO",) and "X200-PRO" in equipment.variants[1]


@pytest.mark.parametrize("before,after", [
    ("X200-Pro", "X200"), ("5.30", "5.31"), ("kPa", "MPa"), ("不超过", "超过"),
    ("不超过", "不低于"), ("2025-02-01", "2024-02-01"), ("工作压力", "额定电压"),
])
def test_changed_entity_or_relation_falls_back(before, after):
    original = "X200-Pro在2025-02-01的工作压力是否不超过5.30 kPa？"
    plan = ask(original, domain="equipment", rewriter=lambda q: q.replace(before, after))
    assert plan.variants == (original,) and plan.rewrite_reason == "protected_change"


def test_rewriter_accepted_and_semantic_corruption_rejected():
    first = "溪北个人棚备要啥材料？"
    suggestion = "溪北区个人雨棚备案需要什么材料？"
    plan = ask(first, (civic(),), rewriter=lambda _: suggestion)
    assert plan.variants == (first, suggestion)
    for changed in ("企业", "家庭", ""):
        rejected = ask(first, (civic(),), rewriter=lambda _, value=changed: suggestion.replace("个人", value))
        assert rejected.variants == (first,)
    failed = ask(first, (civic(),), rewriter=lambda _: 1 / 0)
    assert failed.variants == (first,) and failed.rewrite_reason == "rewrite_failed"


def test_ablation_switches():
    question = "Ｄ３７第３页的X200-Pro"
    baseline = ask(question, (book(),), domain="equipment", options=Options(understand=False))
    assert baseline.variants == (question,) and not baseline.sources and not baseline.models
    assert baseline.normalized == question and not baseline.query.page_number
    no_rewrite = ask("溪北个人棚备咋办", (civic(),), options=Options(rewrite=False),
                     rewriter=lambda _: pytest.fail("rewriter disabled"))
    assert no_rewrite.variants == ("溪北个人棚备咋办",)
    assert no_rewrite.query.region == "溪北区"


def test_filename_does_not_swallow_leading_model_or_accept_code_prefix():
    plan = ask("X200在D37_泵组规格.xlsx里的额定电压", (book(),), domain="equipment")
    assert plan.sources == ("book",) and plan.models == ("X200",)
    other = ask("D37_泵组修改版.xlsx里X200的额定电压", (book(),), domain="equipment")
    assert not other.sources and other.entities["unmatched_source"] == ("D37_泵组修改版.xlsx",)
    assert not ask("D37A 的功率", (book(),), domain="equipment").sources


def test_invalid_acceptance_date_and_policy_year_before_conditions():
    invalid = ask("溪北个人雨棚备案2024-02-31受理，最晚哪天办结？", (civic(),))
    assert invalid.clarify == "MISSING_TIME"
    policy = ask("溪北个人雨棚备案在2024年受理条件有哪些？", (civic(),))
    assert policy.query.as_of == date(2024, 1, 1) and not policy.clarify


def test_amount_must_be_whole_and_unambiguous():
    plan = ask("溪北个人棚备核定费用1,200.50元，能补多少？", (civic(),))
    assert plan.entities["amount"] == ("1200.50元",) and not plan.clarify
    for basis in ("1200到1400元", "1200至1400元", "100 或200元", "负100元", "1,20元"):
        plan = ask(f"溪北个人棚备核定费用{basis}，能补多少？", (civic(),))
        assert plan.clarify == "MISSING_PARAMETER", basis


def test_catalog_clarification_tracks_the_actual_request_day():
    old = civic(status="DEPRECATED", effective_to=date(2026, 12, 31))
    future = civic("next", region="市级", effective_from=date(2027, 1, 1))
    query = Query(question="个人雨棚备案申请材料")
    assert understand(query, (old, future), Options(), today=date(2026, 10, 1)).clarify == "MISSING_REGION"
    assert understand(query, (old, future), Options(), today=date(2027, 1, 1)).query.region == "市级"


def test_no_mixed_history_or_injected_source():
    ambiguous = ask("它的功率？", domain="equipment", history=("X300流量", "比较X200和X200-Pro"))
    assert not ambiguous.models and ambiguous.clarify == "MISSING_MODEL"
    model = "X200的额定功率是多少？"
    for modified in ("按《未提及的说明书》，" + model, "按泵组参数册" + model, "另一个.xlsx " + model):
        plan = ask(model, (book(),), domain="equipment", rewriter=lambda _, value=modified: value)
        assert plan.variants == (model,) and plan.rewrite_reason == "protected_change"


def test_service_and_safety_intents_do_not_require_a_model():
    service = ask("售后服务需要带什么材料和凭证？", domain="equipment")
    assert service.required == ("服务材料", "凭证") and not service.clarify
    assert "安全" not in service.required and "故障" not in service.required
    risk = ask("设备异常冒烟，材料没齐应该怎么处理？", domain="equipment")
    assert {"安全", "故障", "服务材料"} <= set(risk.required)
    assert {"process", "condition", "multi_evidence"} <= set(risk.intents)
    assert not risk.clarify
    assert {"严禁", "停机", "必须"} <= set(tokenize("严禁打开，必须立即停机", "equipment"))


def test_year_only_comparison_and_coverage_fields():
    plan = ask("比较 2024 与 2026 的标准保修期和延保，什么时候开始算？", domain="equipment")
    assert not plan.clarify and plan.query.compare_dates == (date(2024, 1, 1), date(2026, 1, 1))
    assert {"标准期限", "起算点", "延保"} <= set(plan.required)
    period = ask("现行版保修多少个月", domain="equipment")
    assert "temporal" in period.intents and period.required == ("标准期限",)
    assert not period.clarify and period.query.as_of is None


def test_bare_number_is_not_always_a_year_and_ambiguous_alias_needs_a_source():
    sound = ask("X200 的重量、接口和噪音是否超过 43 dB(A)？", domain="equipment")
    assert sound.required == ("重量", "接口", "噪声") and sound.entities["unit"] == ("dB(A)",)
    assert not ask("X200 的功率是2026 W？", domain="equipment").query.as_of
    other = book().model_copy(update={
        "document_id": "pumps", "document_number": "D78", "document_family_id": "pumps",
        "filename": "pumps.xlsx", "title": "家用泵参数",
    })
    plan = ask("泵组参数册首页的X200噪声", (book(), other), domain="equipment")
    assert plan.clarify == "AMBIGUOUS_SOURCE"
    exact = ask("D78 泵组参数册首页的X200噪声", (book(), other), domain="equipment")
    assert not exact.clarify and exact.sources == ("pumps",) and exact.query.page_number == 1


def test_shared_model_prefix_must_not_turn_into_an_exact_source():
    doc = book().model_copy(update={"aliases": ("X200",)})
    mixed = ask("X200-Pro 和 X200 的重量", (doc,), domain="equipment")
    assert mixed.models == ("X200-PRO", "X200") and not mixed.sources
    extra = ask("D37第2页和第4页", (doc,), domain="equipment")
    assert extra.clarify == "AMBIGUOUS_SOURCE"
    assert extra.entities["page_number"] == ("2", "4")


def test_dangerous_event_and_negation_scope_survive_rewrite():
    text = "运行中冒烟时，禁止拆卸还是禁止通电？"
    plan = ask(text, domain="equipment")
    assert all("冒烟" in q for q in plan.variants)
    shifted = ask("企业不适用，个人适用", domain="civic", rewriter=lambda _: "企业适用，个人不适用")
    assert shifted.variants == ("企业不适用，个人适用",)
    replaced = ask(text, domain="equipment", rewriter=lambda q: q.replace("冒烟", "漏电"))
    assert replaced.variants == (text,)


def test_choose_a_snapshot_for_year_with_version_change():
    first = civic(status="DEPRECATED", effective_to=date(2025, 3, 31))
    second = civic("renewed", document_version="v2", effective_from=date(2025, 4, 1))
    docs = (first, second)
    assert ask("溪北个人棚备2025年的时限", docs).clarify == "MISSING_TIME"
    assert not ask("溪北个人棚备2025年6月的时限", docs).clarify
    assert not ask("溪北个人棚备2025年1月1日的时限", docs).clarify


def test_equipment_failure_order_is_separate_from_an_invalid_receipt():
    safety = ask("售后材料还缺一份，泵体异常应该先处理哪件事？", domain="equipment")
    assert {"服务材料", "故障", "安全"} <= set(safety.required)
    assert {"process", "condition", "multi_evidence"} <= set(safety.intents)
    missing = ask("售后服务的证明材料状态异常，要先补一份凭证吗？", domain="equipment")
    assert missing.required == ("服务材料", "凭证")
    assert "安全" not in missing.required and not missing.clarify
    term = ask("2024版的保修月数从交付开始算吗？", domain="equipment")
    assert term.required == ("标准期限", "起算点") and not term.clarify


def test_english_case_does_not_erase_quantity_or_model_identity():
    plan = ask("M2 和 x200-Pro 的 RATED POWER 分别是 ３０ mW 和 ２ MW 吗？", domain="equipment")
    assert plan.models == ("M2", "X200-PRO")
    assert plan.required == ("额定功率",)
    assert plan.entities["unit"] == ("mW", "MW")
    assert "rated power" in plan.normalized
    assert "额定功率" in tokenize("RATED POWER", "equipment")
    assert tokenize("30 mW", "equipment") != tokenize("30 MW", "equipment")


def test_explicit_filters_do_not_silently_override_the_question():
    doc = civic()
    assert ask("溪北个人棚备材料", (doc,), region="山南区").clarify == "AMBIGUOUS_SCOPE"
    assert ask("溪北个人棚备2024年材料", (doc,), as_of=date(2026, 1, 1)).clarify == "AMBIGUOUS_SCOPE"
    plan = ask("溪北个人棚备2024年材料", (doc,), as_of=date(2024, 6, 8))
    assert not plan.clarify and plan.query.as_of == date(2024, 6, 8)
    page = ask("D37第3页X200功率", (book(),), domain="equipment", page_number=4)
    assert page.clarify == "AMBIGUOUS_SOURCE" and page.query.page_number == 4


def test_two_unrelated_dates_do_not_open_an_implicit_historical_comparison():
    plan = ask("2024年发布，按2026年现行规则的保修期限？", domain="equipment")
    assert not plan.query.compare_dates
    assert plan.query.as_of == date(2026, 1, 1)
    assert plan.entities["published"] == ("2024年",)
    many = ask("比较" + "、".join(f"{year}年" for year in range(1980, 2020)), domain="equipment")
    assert many.clarify == "MISSING_TIME" and not many.query.compare_dates


@pytest.fixture
def roof_policies():
    common = {
        "title": "云溪区屋顶绿化指南", "region": "云溪区", "service_item": "屋顶绿化",
        "applicable_object": "不限", "aliases": (), "document_family_id": "roof",
    }
    return (
        civic("roof-v1", status="DEPRECATED", effective_to=date(2025, 6, 30), **common),
        civic("roof-v2", document_number="岚建〔2025〕2号", document_version="v2",
              effective_from=date(2025, 7, 1), supersedes="roof-v1", **common),
    )


@pytest.mark.parametrize("prior", ["历史政策", "历史文件", "原政策", "旧政策", "旧版", "当时的规定"])
def test_historical_request_needs_a_snapshot(prior, roof_policies):
    question = f"云溪区屋顶绿化{prior}申请材料"
    missing = ask(question, roof_policies)
    assert missing.clarify == "MISSING_TIME"
    assert {"temporal", "clarify"} <= set(missing.intents)
    assert not missing.query.as_of and not missing.query.compare_dates
    assert missing.variants == (question,)
    dated = ask("2025-05-01的" + question, roof_policies)
    assert not dated.clarify and dated.query.as_of == date(2025, 5, 1)
    assert dated.required == ("申请材料",)
    year = ask("2024年的" + question, roof_policies)
    assert not year.clarify and year.query.as_of == date(2024, 1, 1)
    assert ask("2025年的" + question, roof_policies).clarify == "MISSING_TIME"


@pytest.mark.parametrize("phrase", [
    "现行政策", "不要历史政策，只看现行", "不查历史文件", "不是原政策，是现行政策",
    "不按旧政策", "非旧版", "不用对比新旧政策", "只查当前规定，不考虑历史版本",
    "无须查询历史文件", "不看2025年的旧政策，只看现行政策", "历史政策不用查，只看现行",
    "不要查2025-05-01的旧版，只看今天的",
])
def test_current_or_excluded_history_does_not_open_history(phrase, roof_policies):
    plan = ask(f"云溪区屋顶绿化{phrase}申请材料", roof_policies)
    assert not plan.clarify and not plan.query.as_of and not plan.query.compare_dates
    assert "compare" not in plan.intents


def test_history_request_is_distinct_from_topic_or_negation_of_an_attribute(roof_policies):
    historic_site = civic(service_item="历史建筑修缮")
    assert not ask("溪北个人历史建筑修缮申请材料", (historic_site,)).clarify
    for phrase in ("旧政策不需要申请材料吗", "不符合历史政策怎么办理", "当时是不是不需要材料"):
        assert ask("云溪区屋顶绿化" + phrase, roof_policies).clarify == "MISSING_TIME"


def test_only_a_unique_retired_source_can_supply_an_undated_historical_snapshot(roof_policies):
    old, new = roof_policies
    for source in (old.document_number, old.document_id, old.filename):
        plan = ask(f"按{source}的历史政策，申请材料有哪些？", roof_policies)
        assert not plan.clarify and plan.query.as_of == old.effective_from
        assert plan.sources == (old.document_id,)
    for source in (f"《{old.title}》", new.document_number):
        assert ask(f"{source}历史政策申请材料", roof_policies).clarify == "MISSING_TIME"
    ordinary = ask(f"{old.document_number}的现行申请材料", roof_policies)
    assert not ordinary.query.as_of


def test_comparison_needs_both_snapshots_and_distinct_roles(roof_policies):
    topic = "云溪区屋顶绿化新旧政策申请材料对比"
    for prefix in ("", "2025-05-01", "2025-05-01与2025-05-01", "2024年发布，2025年5月1日受理，"):
        assert ask(prefix + topic, roof_policies).clarify == "MISSING_TIME"
    dated = ask("2025-05-01和2025-07-01" + topic, roof_policies)
    assert not dated.clarify
    assert dated.query.compare_dates == (date(2025, 5, 1), date(2025, 7, 1))
    assert not dated.query.as_of
    assert ask(topic, roof_policies, as_of=date(2025, 5, 1)).clarify == "MISSING_TIME"
    assert ask(topic, roof_policies, compare_dates=(date(2025, 5, 1),)).clarify == "MISSING_TIME"
    assert not ask(topic, roof_policies, compare_dates=dated.query.compare_dates).clarify


def test_partial_month_requires_a_day_if_the_rule_changed_mid_month(roof_policies):
    old, new = roof_policies
    docs = (old.model_copy(update={"effective_to": date(2025, 6, 14)}),
            new.model_copy(update={"effective_from": date(2025, 6, 15)}))
    question = "云溪区屋顶绿化申请材料"
    for month in ("2025年6月", "2025-06"):
        assert ask(month + question, docs).clarify == "MISSING_TIME"
        exact = ask(month + question, docs, as_of=date(2025, 6, 20))
        assert not exact.clarify and exact.query.as_of == date(2025, 6, 20)
        assert ask(month + question, docs, as_of=date(2025, 5, 20)).clarify == "AMBIGUOUS_SCOPE"
    assert ask("2025-05" + question, docs).query.as_of == date(2025, 5, 1)
    for malformed in ("2025-05-311", "2025年5月311日", "2025-13", "2025年13月"):
        assert ask(malformed + question, docs).clarify == "MISSING_TIME"
    money = ask("2025年5月核定费用为2025.50元，" + question, docs)
    assert money.entities["amount"] == ("2025.50元",)
    assert money.query.as_of == date(2025, 5, 1) and not money.clarify
    for quantity in ("3个工作日", "3天", "26件", "19份", "25元"):
        plan = ask("2025年5月" + quantity + question, docs)
        assert plan.query.as_of == date(2025, 5, 1)
        assert plan.entities["quantity"] and not plan.clarify


def test_compare_to_today_needs_a_known_current_day(roof_policies):
    query = Query(question="2025-05-01与现行政策对比，云溪区屋顶绿化申请材料有哪些变化？")
    assert understand(query, roof_policies, Options()).clarify == "MISSING_TIME"
    today = date(2026, 10, 1)
    plan = understand(query, roof_policies, Options(), today=today)
    assert not plan.clarify and not plan.query.as_of
    assert plan.query.compare_dates == (date(2025, 5, 1), today)
    assert "compare" in plan.intents


def test_open_interval_does_not_pick_the_excluded_change_day(roof_policies):
    question = "云溪区屋顶绿化申请材料"
    for bound in ("2025-07-01之前", "2025年7月1日以前", "早于2025-07-01", "2025-06-30之后"):
        plan = ask(bound + question, roof_policies)
        assert plan.clarify == "MISSING_TIME" and not plan.query.as_of
    snapshot = ask("截至2025-07-01" + question, roof_policies)
    assert not snapshot.clarify and snapshot.query.as_of == date(2025, 7, 1)


def test_publication_dates_and_model_ids_do_not_set_applicability(roof_policies):
    published = ask("发布日期为2025-05-01的云溪区屋顶绿化旧政策申请材料", roof_policies)
    assert published.clarify == "MISSING_TIME" and not published.query.as_of
    assert published.entities["published"] == ("2025-05-01",)
    model = ask("X-2025-02-01的功率", domain="equipment")
    assert model.models == ("X-2025-02-01",) and not model.query.as_of


@pytest.mark.parametrize("before,after", [
    ("现行政策", "历史政策"),
    ("不查历史政策，只看现行政策", "查历史政策，不看现行政策"),
    ("申请材料不变，办理时限调整", "申请材料变，办理时限不调整"),
    ("不得提交材料", "不必提交材料"),
    ("按2025年5月1日的政策", "按2025年5月1日发布的政策"),
    ("2025-05-01受理，2025-05-02适用", "2025-05-01适用，2025-05-02受理"),
])
def test_rewrite_cannot_change_selection_date_role_or_negation_scope(before, after, roof_policies):
    original = "云溪区屋顶绿化" + before
    plan = ask(original, roof_policies, rewriter=lambda q: q.replace(before, after))
    assert plan.variants == (original,) and plan.rewrite_reason == "protected_change"


def test_shared_nickname_is_a_service_but_a_document_alias_still_pins_the_source():
    north = civic(aliases=("遮阳报备", "溪北棚备细则"))
    south = civic("south", region="溪南区", document_family_id="other", aliases=("遮阳报备", "溪南棚备细则"),
                  title="溪南区雨棚备案指南", document_number="岚建〔2023〕13号")
    for docs in ((north, south), (south, north)):
        plan = ask("溪南个人想做遮阳报备，申请材料有哪些？", docs)
        assert plan.query.service_item == "雨棚备案" and plan.query.region == "溪南区"
        assert not plan.sources and "document_name" not in plan.entities and not plan.clarify
        assert "雨棚备案" in plan.variants[1]
        assert ask("个人遮阳报备材料", docs).clarify == "MISSING_REGION"
        assert ask("溪南棚备细则个人要交什么？", docs).sources == ("south",)
        assert ask("按《不存在的遮阳报备》，溪南个人申请材料？", docs).entities["unmatched_source"]


def test_ambiguous_service_alias_cannot_select_the_last_catalog_entry():
    first = civic(aliases=("雨备",))
    second = civic("other", service_item="雨水备案", document_family_id="rain", aliases=("雨备",))
    for docs in ((first, second), (second, first)):
        assert ask("溪北个人雨备怎么申请？", docs).clarify == "AMBIGUOUS_SOURCE"


def test_service_terms_are_not_applicants_or_requested_fields():
    doc = civic(service_item="家庭遮阳补贴", aliases=("遮阳补贴",))
    plan = ask("溪北个人申请家庭遮阳补贴，信息变更要提交什么？", (doc,))
    assert plan.query.applicable_object == "个人" and "compare" not in plan.intents
    assert plan.required == ("申请材料",) and "calculation" not in plan.intents
    assert plan.entities["row"] == ("信息变更",)
    assert ask("溪北家庭遮阳补贴申请材料", (doc,)).clarify == "MISSING_OBJECT"
    both = ask("溪北个人和家庭申请家庭遮阳补贴，受理条件？", (doc,))
    assert both.entities["applicable_object"] == ("个人", "家庭")
    followup = ask("那首次材料呢？", (doc,), history=("溪北个人申请家庭遮阳补贴",))
    assert followup.query.applicable_object == "个人"
    assert followup.entities["row"] == ("首次申请",)
    assert followup.required == ("申请材料",)
    changed = ask(plan.query.question, (doc,), rewriter=lambda q: q.replace("个人", "家庭"))
    assert changed.variants == (plan.query.question,)


def test_subsidy_name_still_allows_explicit_amount_and_rule_requests():
    docs = (civic(service_item="家庭遮阳补贴"),)
    prefix = "溪北个人申请家庭遮阳补贴"
    rule = ask(prefix + "的比例和上限是多少？", docs)
    assert rule.required == ("补贴",) and "calculation" not in rule.intents
    amount = ask(prefix + "，核定费用320元，能拿多少？", docs)
    assert amount.required == ("补贴",) and "subsidy" in amount.intents and not amount.clarify
    assert ask(prefix + "，帮我算算能拿多少？", docs).clarify == "MISSING_PARAMETER"
    deadline = ask(prefix + "，2026-03-05受理，哪天办结？", docs)
    assert not deadline.clarify and "deadline" in deadline.intents and "subsidy" not in deadline.intents
    materials = ask(prefix + "，核定费用320元，要带什么材料？", docs)
    assert materials.required == ("申请材料",) and "calculation" not in materials.intents


@pytest.mark.parametrize(("phrase", "required", "rows"), [
    ("遮阳布要用够多久才行", ("受理条件",), ()),
    ("要持什么证才能申请", ("受理条件",), ()),
    ("备案年限有什么要求", ("受理条件",), ()),
    ("受理后多久能办好", ("办理时限",), ()),
    ("办结要几个工作日", ("办理时限",), ()),
    ("第一次去带啥", ("申请材料",), ("首次申请",)),
    ("首次受理条件", ("受理条件",), ("首次申请",)),
    ("首次办理要交哪份凭证", ("申请材料",), ("首次申请",)),
    ("补交材料需在通知后几日内提交、办理要几个工作日", ("受理条件", "办理时限"), ("补交材料",)),
    ("信息变更能否受理，有哪些例外", ("例外",), ("信息变更",)),
    ("从交材料到领取回执要走什么流程", ("办理流程",), ()),
    ("申请材料和办理流程", ("申请材料", "办理流程"), ()),
    ("审批人的姓名是什么", ("审批人姓名",), ()),
    ("工作人员什么时候下班", (), ()),
])
def test_civic_requests_preserve_the_field_and_row(phrase, required, rows):
    plan = ask("溪北个人棚备，" + phrase, (civic(),))
    assert plan.required == required and plan.entities.get("row", ()) == rows
    assert not plan.clarify and "calculation" not in plan.intents


def test_service_action_can_precede_the_item_without_matching_a_bare_noun():
    doc = civic(service_item="邻里乐器课报名", aliases=())
    plan = ask("个人要报名邻里乐器课，首次受理条件是什么？", (doc,))
    assert plan.query.service_item == doc.service_item and plan.clarify == "MISSING_REGION"
    assert not ask("个人咨询邻里乐器课排期", (doc,)).query.service_item


def test_accepted_on_selects_the_rules_for_that_application_but_not_for_a_comparison(roof_policies):
    prefix = "云溪区2025年3月4日受理屋顶绿化，"
    plan = ask(prefix + "应当提交什么？", roof_policies)
    assert plan.entities["accepted_on"] == ("2025-03-04",)
    assert plan.query.as_of == date(2025, 3, 4) and not plan.clarify
    assert plan.required == ("申请材料",) and "calculation" not in plan.intents
    assert ask(prefix + "新旧政策对比", roof_policies).clarify == "MISSING_TIME"
    assert ask(prefix + "还是2025-08-02受理，材料？", roof_policies).clarify == "MISSING_TIME"
    assert ask(prefix + "材料？", roof_policies, as_of=date(2026, 1, 1)).clarify == "AMBIGUOUS_SCOPE"
    assert ask(prefix + "现行政策申请材料？", roof_policies).clarify == "MISSING_TIME"


@pytest.mark.parametrize(("locator", "field"), [("第3页", "page_number"), ("第3张幻灯片", "slide_number")])
def test_a_locator_for_the_exception_clause_is_local_only_when_unambiguous(locator, field):
    prefix = "溪北个人棚备"
    question = prefix + "首次受理条件和" + locator + "的例外情况分别是什么？"
    local = ask(question, (civic(),))
    assert local.required == ("受理条件", "例外") and not local.clarify
    assert local.entities["exception_" + field] == ("3",)
    assert getattr(local.query, field) is None and "source" in local.intents
    for plan in (ask(prefix + locator + "受理条件和例外", (civic(),)),
                 ask(prefix + locator + "例外", (civic(),)), ask(question, (civic(),), **{field: 3})):
        assert getattr(plan.query, field) == 3 and "exception_" + field not in plan.entities
    assert ask(question, (civic(),), **{field: 4}).clarify == "AMBIGUOUS_SOURCE"


@pytest.mark.parametrize("phrase", ["首次办理材料是什么", "信息变更需要提交哪些材料", "开门够多久才行"])
def test_rewritten_civic_requests_keep_the_question_and_its_subject(phrase):
    original = "溪北个人棚备" + phrase
    plan = ask(original, (civic(),))
    assert plan.variants[0] == original
    assert plan.variants[1].startswith("溪北区个人雨棚备案")
    assert "申请申请" not in plan.variants[1] and "材料申请材料" not in plan.variants[1]
    if "够多久" in phrase:
        assert "够多久" in plan.variants[1]


def test_ask_about_a_material_deadline_does_not_request_a_workday_calculation():
    plan = ask("溪北个人棚备最晚什么时候交材料？", (civic(),))
    assert "calculation" not in plan.intents and not plan.clarify
    assert plan.required == ("提交期限",)


@pytest.mark.parametrize("phrase", ["是否受理", "能受理一人合办吗", "允许直接递交吗"])
def test_eligibility_question_does_not_assume_every_case_is_excluded(phrase):
    plan = ask("溪北个人棚备" + phrase, (civic(),))
    assert "condition" in plan.intents and not plan.required


def test_repeated_global_page_must_not_be_lifted_for_a_local_exception():
    question = "溪北个人棚备第2页受理条件和第2页例外分别是什么？"
    plan = ask(question, (civic(),))
    assert plan.query.page_number == 2 and "exception_page_number" not in plan.entities


def test_a_named_source_or_topic_can_identify_what_percentage_is_being_asked_for():
    doc = civic(service_item="节能补助", title="溪北节能补助细则")
    question = "比例和上限是多少？"
    for plan in (ask("《溪北节能补助细则》" + question, (doc,)),
                 ask("溪北个人" + question, (doc,), service_item="节能补助"),
                 ask("那" + question, (doc,), history=("溪北个人节能补助",))):
        assert plan.required == ("补贴",) and not plan.clarify
    assert not ask("溪北个人棚备" + question, (civic(),)).required


def test_passive_acceptance_and_unspecified_deadline_missing_basis():
    full = ask("溪北个人棚备2025-05-03被受理，哪天办结？", (civic(),))
    assert full.entities["accepted_on"] == ("2025-05-03",) and not full.clarify
    assert "deadline" in full.intents
    assert ask("溪北个人棚备截止日期是哪一天？", (civic(),)).clarify == "MISSING_PARAMETER"


def test_waiting_for_service_and_meeting_a_duration_requirement_are_distinct():
    for phrase in ("受理后要等多久才行", "办理需要多久才行"):
        assert ask("溪北个人棚备" + phrase, (civic(),)).required == ("办理时限",)
    for phrase in ("备案满多久才行", "要求展示几件样品"):
        assert ask("溪北个人棚备" + phrase, (civic(),)).required == ("受理条件",)
