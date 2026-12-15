"""模型供应商适配器抽象契约。"""
from abc import ABC, abstractmethod
from typing import Any

import httpx

from app.core.ssrf import validate_internal_model_url


class UpstreamError(Exception):
    """上游返回的、可安全展示给用户的错误信息。

    F2-07：参数不合规（如 temperature 只能为 1）必须让运维与用户看到具体原因，
    不能再统一吞成「服务暂时不可用」。构造时只接受清洗后的短文本。
    """

    def __init__(self, message: str, status_code: int | None = None):
        """保存截断后的错误文案与上游状态码。"""
        super().__init__(message[:UPSTREAM_ERROR_MAX_CHARS])
        self.status_code = status_code


UPSTREAM_ERROR_MAX_CHARS = 200


def upstream_error_from_response(response: httpx.Response) -> UpstreamError:
    """从上游 4xx 响应提取 message，截断并去敏，不回显 URL/密钥/请求体。"""
    message = ""
    try:
        body = response.json()
        if isinstance(body, dict):
            error = body.get("error") or {}
            message = (
                error.get("message") if isinstance(error, dict) else str(error)
            ) or body.get("message") or ""
    except (ValueError, TypeError, RuntimeError):
        # RuntimeError 覆盖 httpx 的 ResponseNotRead（流式响应未读），
        # 防止提取失败反而把异常逃逸成通用文案。
        message = ""
    if not message:
        # 纯文本响应只取首行，避免把整个 HTML 错误页塞给用户。
        try:
            text = response.text
            message = text.splitlines()[0] if text else ""
        except RuntimeError:
            # 流式响应未读时 .text 同样抛 ResponseNotRead。
            message = ""
    if not message:
        message = "上游请求被拒绝"
    # 去敏：URL 与可能的密钥片段不出现在用户可见文案里。
    message = message.replace(response.request.url.host, "[模型地址]") if response.request else message
    return UpstreamError(message, response.status_code)


class OpenAICompatibleAdapter(ABC):
    """OpenAI 兼容供应商基类，统一客户端构造与模型路径。"""

    def __init__(self, base_url: str, api_key: str | None = None):
        """保存供应商地址与密钥，并做 SSRF 校验。"""
        self.base_url = validate_internal_model_url(base_url).rstrip("/")
        self.api_key = api_key

    @property
    def models_path(self) -> str:
        """模型列表绝对路径，避免 base_url 已含 /v1 时拼出 /v1/v1/models。"""
        return f"{self.base_url}/models" if self.base_url.endswith("/v1") else f"{self.base_url}/v1/models"

    @property
    def chat_path(self) -> str:
        """对话补全绝对路径，与 models_path 同样的拼接规则。"""
        return f"{self.base_url}/chat/completions" if self.base_url.endswith("/v1") else f"{self.base_url}/v1/chat/completions"

    @abstractmethod
    async def list_models(self) -> list[dict[str, Any]]:
        """列出供应商可用模型。"""
        raise NotImplementedError

    def build_client(self, timeout: int = 30) -> httpx.AsyncClient:
        """构造带鉴权与超时的客户端；流式对话用更长超时。"""
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        return httpx.AsyncClient(base_url=self.base_url, headers=headers, timeout=timeout)
