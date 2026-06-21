"""Gemini API 客户端封装"""

import time
import requests
from pathlib import Path

BASE_URL = "http://localhost:6969"
REQUEST_INTERVAL = 1.0  # 请求间隔（秒），避免频率过高
_last_request_time = 0.0


def _rate_limit():
    """等足间隔时间再发下一个请求"""
    global _last_request_time
    elapsed = time.time() - _last_request_time
    if elapsed < REQUEST_INTERVAL:
        time.sleep(REQUEST_INTERVAL - elapsed)
    _last_request_time = time.time()


def chat(message: str, session_id: str = "planner", files: list[str] | None = None) -> dict:
    """发送消息到 gemini-chat，支持附带文件路径"""
    _rate_limit()
    payload = {"message": message, "session_id": session_id}
    if files:
        # 统一转绝对路径（gemini-chat 服务可能不在同一目录运行）
        payload["files"] = [str(Path(f).resolve()) for f in files]
    try:
        resp = requests.post(f"{BASE_URL}/gemini-chat", json=payload, timeout=600)
        resp.raise_for_status()
    except requests.exceptions.HTTPError as e:
        # 透传上游错误详情
        detail = ""
        if e.response is not None:
            try:
                detail = e.response.text[:500]
            except Exception:
                pass
        raise RuntimeError(
            f"gemini-chat 返回 {e.response.status_code}（session: {session_id}, "
            f"files: {files}）: {detail}"
        ) from e
    except requests.exceptions.ConnectionError as e:
        raise RuntimeError(f"无法连接 gemini-chat 服务 ({BASE_URL})，请确认服务已启动") from e
    except requests.exceptions.Timeout:
        raise RuntimeError(f"gemini-chat 请求超时（session: {session_id}）")
    return resp.json()


def chat_raw(message: str, session_id: str = "planner", files: list[str] | None = None) -> str:
    """发送消息并直接返回文本内容"""
    result = chat(message, session_id, files)
    if isinstance(result, dict):
        return result.get("text") or result.get("response") or result.get("message") or str(result)
    return str(result)
