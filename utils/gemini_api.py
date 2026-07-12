"""Gemini API 客户端 — 用 /gemini-chat 端点（文件路径直传，稳定可靠）"""

import time
from pathlib import Path

import requests


BASE_URL = "http://localhost:6969"
REQUEST_INTERVAL = 1.0
_last_request_time = 0.0


def _rate_limit():
    global _last_request_time
    elapsed = time.time() - _last_request_time
    if elapsed < REQUEST_INTERVAL:
        time.sleep(REQUEST_INTERVAL - elapsed)
    _last_request_time = time.time()


def chat(message: str, conversation_id: str | None = None,
         files: list[str] | None = None,
         system_prompt: str | None = None,
         model: str = "gemini-3-flash") -> dict:
    """发送消息到 Gemini（/gemini-chat 端点，文件路径直传）

    Args:
        message: 文本消息
        conversation_id: 续对话时传入，首次留空
        files: 文件路径列表（直接传路径，无需 base64）
        system_prompt: 系统提示词
        model: 模型名

    Returns:
        {"text": ..., "conversation_id": ...}
    """
    _rate_limit()

    full_message = f"{system_prompt}\n\n{message}" if system_prompt else message

    payload = {"model": model, "message": full_message}
    if files:
        payload["files"] = [str(Path(f).resolve()) for f in files]
    if conversation_id:
        payload["conversation_id"] = conversation_id

    t0 = time.time()
    try:
        resp = requests.post(f"{BASE_URL}/gemini-chat", json=payload, timeout=600)
        elapsed = time.time() - t0
        resp.raise_for_status()
        data = resp.json()
        text = data.get("response") or data.get("text") or data.get("message") or str(data)
        new_cid = data.get("conversation_id") or conversation_id or "planner"


        return {"text": text, "conversation_id": new_cid}
    except requests.exceptions.HTTPError as e:
        elapsed = time.time() - t0
        detail = ""
        if e.response is not None:
            try:
                detail = e.response.text[:500]
            except Exception:
                pass
        raise RuntimeError(f"Gemini 返回 {e.response.status_code}: {detail}") from e
    except requests.exceptions.ConnectionError as e:
        elapsed = time.time() - t0
        raise RuntimeError(f"无法连接 Gemini ({BASE_URL})") from e
    except requests.exceptions.Timeout:
        elapsed = time.time() - t0
        raise RuntimeError("Gemini 请求超时")


def chat_raw(message: str, conversation_id: str | None = None,
             files: list[str] | None = None,
             system_prompt: str | None = None,
             model: str = "gemini-3-flash") -> str:
    result = chat(message, conversation_id, files, system_prompt, model)
    return result.get("text", "")


def send_with_tracking(message: str, conv_key: str,
                       project: dict, config: dict,
                       files: list[str] | None = None,
                       system_prompt: str | None = None) -> str:
    """发送消息并自动跟踪 conversation_id（存入 project.json）"""
    conversations = project.setdefault("conversations", {})
    conv_state = conversations.setdefault(conv_key, {})
    cid = conv_state.get("conversation_id")
    model = config.get("gemini_api", {}).get("model", "gemini-3-flash")

    result = chat(message, conversation_id=cid, files=files,
                  system_prompt=system_prompt, model=model)

    new_cid = result.get("conversation_id")
    if new_cid and new_cid != cid:
        conv_state["conversation_id"] = new_cid
        from utils.project import save_project
        save_project(project)

    return result.get("text", "")
