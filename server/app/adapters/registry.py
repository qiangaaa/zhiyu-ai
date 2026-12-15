"""模型能力枚举与注册表。"""
from enum import StrEnum


class ModelCapability(StrEnum):
    """模型能力：LLM、嵌入、重排、语音转写与语音合成。"""
    LLM = "LLM"
    TEXT_EMBEDDING = "TEXT_EMBEDDING"
    RERANK = "RERANK"
    SPEECH2TEXT = "SPEECH2TEXT"
    TTS = "TTS"


PROVIDER_TYPES = ("vllm", "ollama", "xinference", "custom")
