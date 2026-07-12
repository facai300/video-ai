"""DeepSeek API 客户端 — OpenAI 兼容格式 (POST /v1/chat/completions)"""

import base64
import mimetypes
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
         files: list[str] | None = None,
         system_prompt: str | None = None,
         model: str = DEFAULT_MODEL) -> dict:
    """发送消息到 DeepSeek (OpenAI 兼容格式 POST /v1/chat/completions)"""
    _rate_limit()

    messages = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})

    if files:
        content_parts = [{"type": "text", "text": message}]
        for f in files:
            path = Path(f)
            with open(path, "rb") as fh:
                b64 = base64.b64encode(fh.read()).decode("utf-8")
            mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            content_parts.append({
                "type": "file",
                "file": {"filename": path.name, "file_data": f"data:{mime};base64,{b64}"},
            })
        messages.append({"role": "user", "content": content_parts})
    else:
        messages.append({"role": "user", "content": [{"type": "text", "text": message}]})

    payload = {"model": model, "messages": messages}
    if conversation_id:
        payload["conversation_id"] = conversation_id

    t0 = time.time()
    try:
        resp = requests.post(f"{BASE_URL}/v1/chat/completions", json=payload, timeout=600)
        elapsed = time.time() - t0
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
        elapsed = time.time() - t0
        detail = ""
        if e.response is not None:
            try:
                detail = e.response.text[:500]
            except Exception:
                pass

        # 410 Gone → 会话过期，清空 conversation_id 重试一次
        if e.response is not None and e.response.status_code == 410 and conversation_id:
            print("  ⚠ DeepSeek 会话已过期，正在创建新会话...")
            payload.pop("conversation_id", None)
            t1 = time.time()
            resp2 = requests.post(f"{BASE_URL}/v1/chat/completions", json=payload, timeout=600)
            elapsed2 = time.time() - t1
            resp2.raise_for_status()
            data2 = resp2.json()
            text2 = ""
            if "choices" in data2 and len(data2["choices"]) > 0:
                choice = data2["choices"][0]
                if "message" in choice and "content" in choice["message"]:
                    text2 = choice["message"]["content"] or ""
            new_cid2 = data2.get("conversation_id")

            return {"text": text2, "conversation_id": new_cid2}

        raise RuntimeError(f"DeepSeek API 返回 {e.response.status_code}: {detail}") from e
    except requests.exceptions.ConnectionError as e:
        elapsed = time.time() - t0
        raise RuntimeError(f"无法连接 DeepSeek API ({BASE_URL})") from e
    except requests.exceptions.Timeout:
        elapsed = time.time() - t0
        raise RuntimeError("DeepSeek API 请求超时")

def chat_raw(message: str, conversation_id: str | None = None,
             files: list[str] | None = None,
             system_prompt: str | None = None,
             model: str = DEFAULT_MODEL) -> str:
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
    ds_config = config.get("deepseek_api", {})
    model = ds_config.get("model", DEFAULT_MODEL)

    result = chat(message, conversation_id=cid, files=files,
                  system_prompt=system_prompt, model=model)

    new_cid = result.get("conversation_id")
    if new_cid and new_cid != cid:
        conv_state["conversation_id"] = new_cid
        from utils.project import save_project
        save_project(project)

    return result.get("text", "")
