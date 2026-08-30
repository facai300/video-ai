"""阶段5: 方案 — 描述文档+解说词 → 运营 DeepSeek，生成剪辑方案文件"""

import json
from pathlib import Path

from utils.deepseek_api import send_with_tracking as ds_send
from utils.project import save_project, save_prompt, save_response


def run(project: dict, config: dict) -> dict:
    """执行方案阶段"""
    video_dir = Path(project["video_dir"])
    desc_file = project.get("descriptions_file")

    if not desc_file or not Path(desc_file).exists():
        desc_summary = video_dir / "descriptions" / "descriptions.md"
        if desc_summary.exists():
            desc_file = str(desc_summary)
            project["descriptions_file"] = desc_file
        else:
            raise RuntimeError("没有描述文档，请先运行描述阶段")

    if project.get("plans"):
        cs = project.get("clip_scheme_file")
        if cs and Path(cs).exists():
            print(f"  [跳过] 已有 {len(project['plans'])} 个方案")
            return project
        print(f"  [重做] 方案文件缺失，重新生成")

    plan_prompt = Path("prompts/plan_deepseek.txt").read_text(encoding="utf-8")

    segment_times = project.get("segment_times", {})
    if segment_times:
        times_text = "\n".join(
            f"  {name}: {t.get('start_tc','?')} → {t.get('end_tc','?')} ({t.get('duration','?')}s)"
            for name, t in sorted(segment_times.items())
        )
        plan_prompt += f"\n\n片段时间信息：\n{times_text}"

    desc_content = Path(desc_file).read_text(encoding="utf-8")

    # 收集附件文件
    attach_files = [desc_file]
    narration_file = project.get("narration_file")
    if narration_file and Path(narration_file).exists():
        attach_files.append(narration_file)

    user_message = "请根据附件中的视频描述文档和解说词，制定剪辑方案。"

    save_prompt(project, "plan_deepseek", user_message)

    print("  [方案] 发送描述文档和解说词给运营 DeepSeek ...")
    response = ds_send(
        user_message,
        "operations", project, config,
        files=attach_files,
        system_prompt=plan_prompt,
    )
    save_response(project, "plan_deepseek", {"response": response})

    # 保存剪辑方案到文件
    clip_scheme_file = video_dir / "descriptions" / "clip_scheme.txt"
    clip_scheme_file.write_text(response, encoding="utf-8")
    project["clip_scheme_file"] = str(clip_scheme_file)
    project["clip_scheme_round"] = 1

    plans = _parse_plans(response)
    project["plans"] = plans
    project["current_phase"] = "narrate"
    save_project(project)

    print(f"  ✓ 方案完成: → {clip_scheme_file.name}")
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
    match = re.search(r'\[[\s\S]*\{(?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*\}[\s\S]*\]', response)
    if not match:
        match = re.search(r'\{[\s\S]*"plans"[\s\S]*\}', response)
    if match:
        try:
            data = json.loads(match.group())
            if isinstance(data, dict) and "plans" in data:
                return data["plans"]
            if isinstance(data, list):
                return data
        except json.JSONDecodeError:
            pass

    print("  ⚠ 无法解析方案 JSON，将整个响应作为单方案处理")
    return [{"场景": "未命名内容", "plan_raw": response}]


def plan_to_text(plan: dict) -> str:
    """将 DeepSeek 的方案 dict（含中文键）转为纯文本"""
    parts = []
    for key in ("场景", "时间码", "节奏要求", "剪辑手法", "理由"):
        val = plan.get(key, "")
        if val:
            parts.append(f"{key}：{val}")
    return "\n".join(parts)


def plan_content_name(plan: dict) -> str:
    """从方案 dict 中提取显示名"""
    return plan.get("场景", plan.get("content", "未命名内容"))
