import re

RECORDS = re.compile(r"取证|凭证|证据|留存|保留|拍照|录像|记录|登记|存档|归档|截图|资料|材料|补证|补录|日志")
_COLLECT = re.compile(r"为.{0,8}(?:材料|资料|记录|日志|凭证|证据)|取证|补证|补录|拍照|录像|截图|留存|补齐|采集|收集")
PROHIBITION = re.compile(r"禁止|不得|严禁|不应|不可|不要|切勿|不能|勿")
OPERATING = re.compile(r"(?:运行|运转|开机|通电|启动|重启|复现|操作|试机|重试)(?!日志|记录|说明|手册|参数|状态|数据)")


def prohibits_running_for_records(text: str) -> bool:
    warning = PROHIBITION.search(text)
    return bool(warning and _COLLECT.search(text) and OPERATING.search(text, warning.end()))


def missing_records(question: str) -> bool:
    return bool(RECORDS.search(question) and re.search(r"缺|补|继续|不全|不足|不齐|未齐|没有", question))
