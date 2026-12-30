import re

RECORDS = re.compile(r"取证|凭证|证据|留存|保留|拍照|录像|记录|登记|存档|归档|截图|资料|材料|补证|补录|日志")
PROHIBITION = re.compile(r"禁止|不得|严禁|不应|不可|不要|切勿|不能|勿")
OPERATING = re.compile(
    r"(?:运行|运转|开机|通电|启动|重启|复现|操作(?!员|人员)|试机|重试)(?!日志|记录|说明|手册|参数|状态|数据)"
)
_RECORD_PURPOSE = (
    r"(?:取证|补证|拍照|录像|截图|补录|"
    r"(?:补齐|补充|留存|采集|收集|补录|保存|获取)(?:更多|现场|报修|故障|取证|运行|完整)?"
    r"(?:材料|资料|记录|日志|凭证|证据|录像|波形|截图|数据|照片|视频))"
)
_RUN_BAN = re.compile(
    rf"(?<!不)(?<!没有)(?<!并非)(?:{PROHIBITION.pattern})(?:仅|只)?为了?{_RECORD_PURPOSE}"
    r"[,，]?(?:而)?(?:(?:要求|让|指示)(?:用户|客户|操作员|操作人员|现场人员))?"
    r"(?:在[\w、]{1,30}(?:时|下|中))?(?:继续|重新|再次|反复|强行)?"
    rf"{OPERATING.pattern}"
)


def prohibits_running_for_records(text: str) -> bool:
    return bool(_RUN_BAN.search(text))


def missing_records(question: str) -> bool:
    return bool(RECORDS.search(question) and re.search(r"缺|补|继续|不全|不足|不齐|未齐|没有", question))
