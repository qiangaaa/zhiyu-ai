"""对话附件的公开视图：不返回服务端存储路径与提取出的原文。"""
from typing import Literal

from pydantic import BaseModel, ConfigDict


class ChatAttachmentOut(BaseModel):
    """消息附件元数据；前端据此展示图片缩略图或文件卡片。"""

    model_config = ConfigDict(from_attributes=True)

    id: str
    filename: str
    mime_type: str
    size: int
    kind: Literal["image", "file"]
    # 文本类附件是否成功提取正文；图片不参与提取。
    text_ready: bool = False
    # 历史摘要与文档分片数（前端仅做展示/提示）。
    summary: str = ""
    chunk_count: int = 0
    content_key: str = ""
