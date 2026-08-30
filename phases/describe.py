"""阶段3: 描述 — 两段式：先发送确认，再获取逐段描述，追加到描述文档"""

from pathlib import Path

from utils.gemini_api import send_with_tracking
from utils.project import save_project, save_prompt, save_response


def run(project: dict, config: dict) -> dict:
    """执行描述阶段"""
    session_mode = project.get("session_mode", "new")
    conversations = project.setdefault("conversations", {})
    if session_mode != "reuse" and "planner" in conversations:
        # 新会话模式：重置 planner
        del conversations["planner"]
        save_project(project)

    segments = project.get("segments", [])
    video_dir = Path(project["video_dir"])
    desc_dir = video_dir / "descriptions"
    desc_dir.mkdir(exist_ok=True)

    if not segments:
        seg_dir = video_dir / "segments"
        if seg_dir.exists():
            found = sorted(seg_dir.glob("*.mp4"))
            if found:
                segments = [str(f) for f in found]
                project["segments"] = segments
                print(f"  [恢复] 从目录找到 {len(segments)} 个片段")
            else:
                raise RuntimeError(f"segments 目录 {seg_dir} 中没有 mp4 文件")
        else:
            raise RuntimeError("没有片段需要描述")

    ack_prompt = Path("prompts/describe_role_ack.txt").read_text(encoding="utf-8")
    desc_prompt = Path("prompts/describe_role_desc.txt").read_text(encoding="utf-8")

    described = project.get("descriptions", {})

    # ====== 第一遍：依次发送片段给 Gemini，只确认收到 ======
    print("\n  [第一遍] 发送切片给描述角色确认...")
    for seg_path in segments:
        seg_name = Path(seg_path).stem
        if seg_name in described:
            dpath = Path(described[seg_name])
            if dpath.exists():
                print(f"  [跳过-已处理] {seg_name}")
                continue
            # 文件不存在，重新处理
            print(f"  [重做] {seg_name} 描述文件缺失，重新发送")

        print(f"  [发送] {seg_name} → 确认中 ...")
        save_prompt(project, f"describe_ack_{seg_name}", ack_prompt)

        resp = send_with_tracking(
            ack_prompt, "planner", project, config,
            files=[seg_path],
        )
        save_response(project, f"describe_ack_{seg_name}", {"response": resp})
        print(f"    ⬆ 已确认: {resp.strip() or '1'}")

    print("  ✓ 所有切片已发送确认")

    # ====== 第二遍：逐个获取描述，追加到文档 ======
    print("\n  [第二遍] 获取每个片段的描述...")

    desc_summary = desc_dir / "descriptions.md"

    for seg_path in segments:
        seg_name = Path(seg_path).stem

        if seg_name in described:
            desc_file = Path(described[seg_name])
            if desc_file.exists():
                print(f"  [跳过] {seg_name} 已描述")
                continue

        print(f"  [描述] {seg_name} ...")
        prompt_with_name = desc_prompt.replace("{video_name}", seg_name)
        save_prompt(project, f"describe_desc_{seg_name}", prompt_with_name)

        response = send_with_tracking(
            prompt_with_name, "planner", project, config,
        )
        save_response(project, f"describe_desc_{seg_name}", {"response": response})

        desc_file = desc_dir / f"{seg_name}.md"
        desc_file.write_text(response, encoding="utf-8")

        segment_times = project.get("segment_times", {})
        t = segment_times.get(seg_name, {})
        header = f"## {seg_name}"
        if t:
            header += f"（{t.get('start_tc','?')} → {t.get('end_tc','?')}，时长 {t.get('duration','?')}s）"

        entry = f"{header}\n{response}\n\n"
        with open(desc_summary, "a", encoding="utf-8") as f:
            f.write(entry)

        described[seg_name] = str(desc_file)
        project["descriptions"] = described
        save_project(project)

    project["descriptions_file"] = str(desc_summary)
    project["current_phase"] = "plan"
    save_project(project)
    print(f"\n  ✓ 描述完成: {len(described)} 个片段 → {desc_dir}/")
    return project
