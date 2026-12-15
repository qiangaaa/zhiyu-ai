"""分类路由规则的校验与编译：只支持关键词 + `*` / `?` 通配，不跑完整正则。

管理员在页面里填的是「关键词」，不是代码。限制条数与长度、禁用完整正则语法，
避免 ReDoS；大小写与全半角由调用方归一化后再匹配。
"""
import re

MAX_RULES = 50
MAX_RULE_LENGTH = 200


def validate_rules(rules: object) -> list[str]:
    """校验并清理规则列表；非法输入抛 ValueError（调用方转 400）。"""
    if not isinstance(rules, list) or len(rules) > MAX_RULES:
        raise ValueError(f"规则必须是数组且不超过 {MAX_RULES} 条")
    cleaned: list[str] = []
    for item in rules:
        if not isinstance(item, str):
            raise ValueError("规则必须是字符串")
        value = item.strip()
        if not value:
            raise ValueError("规则不能为空")
        if len(value) > MAX_RULE_LENGTH:
            raise ValueError(f"单条规则不能超过 {MAX_RULE_LENGTH} 字符")
        if all(ch in "*?" for ch in value):
            raise ValueError("规则不能只由通配符组成（会把所有问题都路由到该分类）")
        cleaned.append(value)
    return cleaned


def compile_rules(rules: list[str]) -> list[re.Pattern[str]]:
    """把关键词编译成安全模式：`*`→任意串，`?`→单字符，其余全部转义。"""
    compiled: list[re.Pattern[str]] = []
    for rule in rules:
        pieces = [
            ".*" if ch == "*" else "." if ch == "?" else re.escape(ch)
            for ch in rule
        ]
        compiled.append(re.compile("".join(pieces), re.IGNORECASE))
    return compiled
