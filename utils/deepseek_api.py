"""DeepSeek API 客户端 — OpenAI 兼容格式 (POST /v1/chat/completions)"""

import time
from pathlib import Path

import requests

BASE_URL = "http://localhost:6969"
DEFAULT_MODEL = "deepseek/deepseek-v3"
REQUEST_INTERVAL = 1.0
_last_request_time = 0.0


def _rate_limit():
    global _last_request_time
    elapsed = time.time() - _last_request_time
    if elapsed < REQUEST_INTERVAL:
        time.sleep(REQUEST_INTERVAL - elapsed)
    _last_request_time = time.time()


def chat(message: str, conversation_id: str | None = None,
         system_prompt: str | None = None,
         model: str = DEFAULT_MODEL) -> dict:
    """发送消息到 DeepSeek (OpenAI 兼容格式)

    Args:
        message: 文本消息
        conversation_id: 续对话时传入，首次留空
        system_prompt: 系统提示词
        model: 模型名（默认 deepseek/deepseek-v3）

    Returns:
        {"text": ..., "conversation_id": ...}

    注意：DeepSeek 不支持文件上传。
    """
    _rate_limit()

    messages = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": message})

    payload = {
        "model": model,
        "messages": messages,
    }
    if conversation_id:
        payload["conversation_id"] = conversation_id

    try:
        resp = requests.post(
            f"{BASE_URL}/v1/chat/completions",
            json=payload,
            timeout=600,
        )
        resp.raise_for_status()
        data = resp.json()

        text = ""
        if "choices" in data and len(data["choices"]) > 0:
            choice = data["choices"][0]
            if "message" in choice and "content" in choice["message"]:
                text = choice["message"]["content"] or ""

        new_cid = data.get("conversation_id") or conversation_id
        return {"text": text, "conversation_id": new_cid}

    except requests.exceptions.HTTPError as e:
        detail = ""
        if e.response is not None:
            try:
                detail = e.response.text[:500]
            except Exception:
                pass
        raise RuntimeError(
            f"DeepSeek API 返回 {e.response.status_code}: {detail}"
        ) from e
    except requests.exceptions.ConnectionError as e:
        raise RuntimeError(f"无法连接 DeepSeek API ({BASE_URL})") from e
    except requests.exceptions.Timeout:
        raise RuntimeError("DeepSeek API 请求超时")


def chat_raw(message: str, conversation_id: str | None = None,
             system_prompt: str | None = None,
             model: str = DEFAULT_MODEL) -> str:
    """发送消息并直接返回文本内容"""
    result = chat(message, conversation_id, system_prompt, model)
    return result.get("text", "")


def send_with_tracking(message: str, conv_key: str,
                       project: dict, config: dict,
                       system_prompt: str | None = None) -> str:
    """发送消息并自动跟踪 conversation_id（存入 project.json）

    Args:
        message: 文本消息
        conv_key: 会话键名（如 "operations"），用于在 project 中存取 conversation_id
        project: 项目字典
        config: 配置字典
        system_prompt: 系统提示词

    Returns:
        响应文本
    """
    conversations = project.setdefault("conversations", {})
    cid = conversations.get(conv_key)
    ds_config = config.get("deepseek_api", {})
    model = ds_config.get("model", DEFAULT_MODEL)

    result = chat(message, conversation_id=cid, system_prompt=system_prompt, model=model)

    new_cid = result.get("conversation_id")
    if new_cid and new_cid != cid:
        conversations[conv_key] = new_cid
        from utils.project import save_project
        save_project(project)

    return result.get("text", "")
