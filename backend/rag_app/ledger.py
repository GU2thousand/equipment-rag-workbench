import calendar
import re
from datetime import date
from decimal import Decimal, DecimalException, ROUND_CEILING, ROUND_FLOOR, localcontext


class LedgerError(RuntimeError):
    pass


OP_FIELDS = {
    "add": {"a", "b"}, "add3": {"a", "b", "c"}, "sub": {"a", "b"}, "mul": {"a", "b"}, "div": {"a", "b"},
    "ceil": {"a"}, "floor": {"a"}, "bar_to_kpa": {"a"}, "kpa_to_bar": {"a"},
    "ceil_div_mul": {"minutes", "unit", "price"}, "date_add_months": {"date", "months"},
}


def decimal(value):
    if type(value) not in (str, int, float) or len(str(value)) > 40:
        raise LedgerError("计算参数必须为有限十进制数")
    result = Decimal(str(value))
    if not result.is_finite() or abs(result) > Decimal("1e18") or result.as_tuple().exponent < -30:
        raise LedgerError("计算参数超出允许范围")
    return result


def calculate(op, inputs):
    if not isinstance(op, str) or op not in OP_FIELDS:
        raise LedgerError("不支持的计算算子")
    if not isinstance(inputs, dict) or inputs.keys() != OP_FIELDS[op]:
        raise LedgerError("计算参数与算子不匹配")
    try:
        with localcontext() as ctx:
            ctx.prec = 34
            if op == "date_add_months":
                day = date.fromisoformat(inputs["date"])
                months = decimal(inputs["months"])
                if months != months.to_integral_value() or abs(months) > 1200:
                    raise LedgerError("日期加月需要合理范围内的整数月")
                year, month = divmod(day.year * 12 + day.month - 1 + int(months), 12)
                target = day.replace(year=year, month=month + 1,
                                     day=min(day.day, calendar.monthrange(year, month + 1)[1]))
                return target.isoformat(), f"{day.isoformat()} 加 {months} 月"
            if op == "ceil_div_mul":
                minutes, unit, price = (decimal(inputs[key]) for key in ("minutes", "unit", "price"))
                if unit <= 0 or minutes < 0 or price < 0:
                    raise LedgerError("计费单位必须为正，费用和分钟不能为负")
                result = (minutes / unit).to_integral_value(rounding=ROUND_CEILING) * price
                formula = f"向上取整({minutes}/{unit}) × {price}"
            else:
                a = decimal(inputs["a"])
                if op == "add3":
                    b, c = (decimal(inputs[key]) for key in ("b", "c"))
                    result, formula = a + b + c, f"{a} + {b} + {c}"
                elif op in {"add", "sub", "mul", "div"}:
                    b = decimal(inputs["b"])
                    functions = {"add": (Decimal.__add__, "+"), "sub": (Decimal.__sub__, "−"),
                                 "mul": (Decimal.__mul__, "×"), "div": (Decimal.__truediv__, "÷")}
                    func, symbol = functions[op]
                    result, formula = func(a, b), f"{a} {symbol} {b}"
                elif op == "ceil":
                    result, formula = a.to_integral_value(rounding=ROUND_CEILING), f"向上取整({a})"
                elif op == "floor":
                    result, formula = a.to_integral_value(rounding=ROUND_FLOOR), f"向下取整({a})"
                elif op == "bar_to_kpa":
                    result, formula = a * 100, f"{a} bar × 100"
                else:
                    result, formula = a / 100, f"{a} kPa ÷ 100"
            return format(result.normalize(), "f"), formula
    except (ValueError, TypeError, OverflowError, DecimalException):
        raise LedgerError("计算参数无效或除数为零") from None


def apply_ledger(data, context):
    ledger, condition, calculations = (data.get(key) for key in ("ledger", "condition", "calc"))
    if not isinstance(condition, dict):
        raise LedgerError("缺少适用条件声明")
    state, note = condition.get("state"), condition.get("note")
    if not isinstance(state, str) or state not in {"supported", "missing", "conflict"} or not isinstance(note, str):
        raise LedgerError("适用条件声明无效")
    answered = data["status"] == "answered"
    if answered and state != "supported":
        raise LedgerError("适用条件缺失或冲突，无法定稿")
    if not isinstance(ledger, list) or (answered and not ledger) or len(ledger) > 25:
        raise LedgerError("证据账本结构无效")
    available = {item["citation_id"]: item["text"] for item in context}
    checked = []
    for claim in ledger:
        if (not isinstance(claim, dict) or not isinstance(claim.get("text"), str)
            or not claim["text"].strip() or not isinstance(claim.get("evidence"), list) or not claim["evidence"]):
            raise LedgerError("每条结论需要证据摘录")
        refs = []
        for evidence in claim["evidence"]:
            if not isinstance(evidence, dict):
                raise LedgerError("证据摘录格式无效")
            ident, quote = evidence.get("citation_id"), evidence.get("quote")
            if not isinstance(ident, str) or ident not in available or not isinstance(quote, str):
                raise LedgerError("摘录引用不在当前上下文或摘录格式无效")
            stripped = re.sub(r"\s+", "", quote)
            if not stripped or stripped not in re.sub(r"\s+", "", available[ident]):
                raise LedgerError("摘录未在引用片段找到")
            refs.append({"citation_id": ident, "quote": quote, "matched": True})
        checked.append({"text": claim["text"], "evidence": refs})
    if not isinstance(calculations, list) or len(calculations) > 12 or (not answered and calculations):
        raise LedgerError("计算清单格式或条件无效")
    answer = data["answer"]
    outputs = {}
    intermediates = set()
    results = []
    for item in calculations:
        if not isinstance(item, dict) or not isinstance(item.get("inputs"), dict):
            raise LedgerError("计算项格式无效")
        ident = item.get("id")
        if not isinstance(ident, str) or not re.fullmatch(r"calc[1-9]\d?", ident) or ident in outputs:
            raise LedgerError("计算占位编号无效")
        inputs = {}
        for key, value in item["inputs"].items():
            reference = re.fullmatch(r"(?:\{\{(calc[1-9]\d?)\}\}|(calc[1-9]\d?))", value) if isinstance(value, str) else None
            if reference:
                target = reference[1] or reference[2]
                if target not in outputs:
                    raise LedgerError("计算引用必须指向已完成的步骤")
                intermediates.add(target)
                value = outputs[target]
            inputs[key] = value
        result, formula = calculate(item.get("op"), inputs)
        outputs[ident] = result
        results.append({"id": ident, "op": item["op"], "inputs": inputs,
                        "result": result, "formula": formula})
    placeholder = re.compile(r"\{\{(calc[1-9]\d?)\}\}")
    displayed = set(placeholder.findall(answer))
    if displayed - outputs.keys():
        raise LedgerError("答案引用了不存在的计算步骤")
    missing_results = outputs.keys() - intermediates - displayed
    if missing_results:
        missing_ids = "、".join(sorted(missing_results))
        raise LedgerError(f"答案缺少最终计算结果的占位符（{missing_ids}）")
    answer = placeholder.sub(lambda match: outputs[match[1]], answer)
    return {"answer": answer, "ledger": checked, "condition": condition, "calc": results}
