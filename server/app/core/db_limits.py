"""达梦按字节计长：字符串上限统一按 UTF-8 字节数在入口校验。

SQLite 按字符计、达梦默认按字节计；把上限前移到 Pydantic 校验层，
避免管理员输入长中文名后到 INSERT 时才报数据库错误。
"""


def check_db_bytes(value: str | None, limit: int, label: str) -> str | None:
    if value is not None and len(value.encode("utf-8")) > limit:
        raise ValueError(f"{label}最长 {limit} 字节（约 {limit // 3} 个汉字）")
    return value
