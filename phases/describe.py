"""阶段2: 描述 — AI 描述每个视频片段"""

from pathlib import Path

from utils.gemini_api import chat_raw
from utils.project import save_project, save_prompt, save_response


def run(project: dict, config: dict) -> dict:
    """执行描述阶段"""
    segments = project.get("segments", [])

    # 如果项目里没有片段记录，尝试从目录扫描（兼容旧项目或切片未正确记录）
    if not segments:
        seg_dir = Path(project["project_dir"]) / "segments"
        if seg_dir.exists():
            found = sorted(seg_dir.glob("*.mp4"))
            if found:
                segments = [str(f) for f in found]
                project["segments"] = segments
                print(f"  [恢复] 从目录找到 {len(segments)} 个片段")
            else:
                raise RuntimeError(f"segments 目录 {seg_dir} 中没有 mp4 文件")
        else:
            raise RuntimeError("没有片段需要描述，且 segments 目录不存在")

    prompt_file = Path("prompts") / "describe_prompt.txt"
    base_prompt = prompt_file.read_text(encoding="utf-8")

    for seg_path in segments:
        seg_name = Path(seg_path).stem
        if seg_name in project.get("descriptions", {}):
            print(f"  [跳过] {seg_name} 已描述")
            continue

        print(f"  [描述] {seg_name} ...")

        prompt = base_prompt
        save_prompt(project, f"describe_{seg_name}", prompt)

        response = chat_raw(
            prompt,
            session_id=config["gemini_api"]["planner_session_id"],
            files=[seg_path],
        )
        save_response(project, f"describe_{seg_name}", {"response": response})

        project.setdefault("descriptions", {})[seg_name] = response
        save_project(project)

    # 写出汇总的描述文档（附带时间码，供讨论阶段和方案阶段使用）
    segment_times = project.get("segment_times", {})
    desc_lines = []
    for seg_name, text in project["descriptions"].items():
        t = segment_times.get(seg_name, {})
        if t:
            header = f"## {seg_name}（{t.get('start_tc','?')} → {t.get('end_tc','?')}，时长 {t.get('duration','?')}s）"
        else:
            header = f"## {seg_name}"
        desc_lines.append(f"{header}\n{text}\n")
    desc_content = "\n".join(desc_lines)
    desc_file = Path(project["project_dir"]) / "responses" / "descriptions.md"
    desc_file.write_text(desc_content, encoding="utf-8")
    project["descriptions_file"] = str(desc_file)

    project["current_phase"] = "discuss"
    save_project(project)
    print(f"  ✓ 描述完成: {len(project['descriptions'])} 个片段 → {desc_file.name}")
    return project
