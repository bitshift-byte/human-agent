"""Recognize explicitly authorized preference edits in the user's message."""

import re

_FORGET_REQUEST = re.compile(
    r"^(?:(?:麻烦|请|帮我|给我|以后|从现在起)[，,\s]*)*"
    r"(?:忘掉|忘记|停用|移除|不再(?:使用|沿用|记住)|不要再(?:用|记住)|"
    r"(?:删除|取消)[^\n]{0,50}(?:规则|习惯|偏好|记忆)|把[^\n。]{1,60}(?:忘掉|停用|移除))|"
    r"^(?:please\s+)?(?:forget|stop (?:using|remembering))\b", re.IGNORECASE,
)
_REMEMBER_REQUEST = re.compile(
    r"^(?:(?:麻烦|请|帮我|给我|你)[，,\s]*)*(?:记住|记下|记录这个偏好|长期记下|规定)|"
    r"^(?:以后|今后|从现在起)[^。？?\n]{0,45}(?:改成|改为|一律|统一|必须|沿用|都用|都按|按)|"
    r"^(?:please\s+)?(?:remember|make it a rule|from now on)\b", re.IGNORECASE,
)
_TEACHING_PREFIX = re.compile(
    r"^(?:(?:麻烦|请|帮我|给我|你)[，,\s]*)*(?:记住|记下|记录这个偏好|长期记下|规定)|"
    r"^(?:please\s+)?(?:remember|make it a rule)\b", re.IGNORECASE,
)
_NEXT_ACTION = re.compile(
    r"(?:[。；;\n]\s*(?:(?:然后|再|另外|请|帮我)\s*)+|"
    r"[，,]\s*(?:然后|再|另外|同时|并且?|也)?\s*(?:请(?:你)?|帮我|给我)\s*)"
    r"(?:运行|执行|生成|整理|查找|查看|写入|派单|处理)|"
    r"[.;]\s*(?:then|also|and please)\s+(?:run|execute|create|find|write)\b", re.IGNORECASE,
)
_TEACHING_QUESTION = re.compile(r"^(?:了吗|了没有|没有|吗|么|没|过吗)(?:[？?。！!\s]|$)")
_UNRESOLVED_RULE = re.compile(
    r"(?:这|那)(?:个|条|项|种|一条)?(?:格式|习惯|规则|偏好|写法|要求)?|"
    r"(?:this|that)(?: (?:format|rule|preference))?", re.IGNORECASE,
)


def is_forget_request(text: str) -> bool:
    return _FORGET_REQUEST.match(text.strip()) is not None


def is_remember_request(text: str) -> bool:
    text = text.strip()
    return (
        not is_forget_request(text)
        and _REMEMBER_REQUEST.match(text) is not None
        and _TEACHING_QUESTION.match(_TEACHING_PREFIX.sub("", text, count=1).strip()) is None
    )


def explicit_habit_rule(text: str) -> str | None:
    if not is_remember_request(text):
        return None
    body = _TEACHING_PREFIX.sub("", text.strip(), count=1)
    rule = _NEXT_ACTION.split(body, maxsplit=1)[0].strip(" ：:，,。;；!！\r\n\t")
    lead_clause = re.split(r"[，,。；;\n]", rule, maxsplit=1)[0].strip()
    return rule if rule and not _UNRESOLVED_RULE.fullmatch(lead_clause) else None
