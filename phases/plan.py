"""阶段4: 方案 — 汇总讨论生成可执行方案"""

import json
from pathlib import Path

from utils.gemini_api import chat_raw
from utils.project import save_project, save_prompt, save_response


def run(project: dict, config: dict) -> dict:
    """执行方案阶段"""
    discussions = project.get("discussions", {})
    if not discussions:
        raise RuntimeError("没有讨论内容，请先运行讨论阶段")

    # 讨论文档文件（由 discuss 阶段生成）
    disc_file = project.get("discussions_file")
    if not disc_file or not Path(disc_file).exists():
        raise RuntimeError(f"讨论文档文件不存在: {disc_file}")

    # 原始视频路径
    original_path = project.get("originals", [""])[0]

    # 各片段时间范围
    segment_times = project.get("segment_times", {})
    times_text = "\n".join(
        f"  {name}: {t.get('start_tc','?')} → {t.get('end_tc','?')}  ({t.get('duration','?')}s)"
        for name, t in sorted(segment_times.items())
    ) if segment_times else "  无时间信息"

    # 读取 prompt 模板
    plan_template = Path("prompts/plan_prompt.txt").read_text(encoding="utf-8")
    full_prompt = (plan_template
        .replace("{original_path}", original_path)
        .replace("{segment_times}", times_text))

    planner_session = config["gemini_api"]["planner_session_id"]
    save_prompt(project, "plan", full_prompt)

    print("  [方案] 正在生成方案...")
    response = chat_raw(
        full_prompt,
        session_id=planner_session,
        files=[disc_file],
    )
    save_response(project, "plan", {"response": response})

    # 解析 JSON
    plans = _parse_plans(response)
    project["plans"] = plans
    project["current_phase"] = "execute"
    save_project(project)

    print(f"  ✓ 方案完成: {len(plans)} 个方案")
    return project


def _parse_plans(response: str) -> list:
    """从 AI 响应中解析方案 JSON"""
    try:
        data = json.loads(response)
        if isinstance(data, dict) and "plans" in data:
            return data["plans"]
        if isinstance(data, list):
            return data
    except json.JSONDecodeError:
        pass

    import re
    match = re.search(r'\{[\s\S]*"plans"[\s\S]*\}', response)
    if match:
        try:
            data = json.loads(match.group())
            return data.get("plans", [])
        except json.JSONDecodeError:
            pass

    print("  ⚠ 无法解析方案 JSON，将整个响应作为单方案处理")
    return [{"content": "未命名内容", "plan": response}]
