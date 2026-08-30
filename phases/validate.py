"""阶段5: 验证 — 剪辑方案文件发给描述角色 Gemini，判断是否符合视频事实"""

from pathlib import Path

from utils.gemini_api import send_with_tracking as gemini_send
from utils.deepseek_api import send_with_tracking as ds_send
from utils.project import save_project, save_prompt, save_response


def run(project: dict, config: dict) -> dict:
    """执行验证阶段"""
    clip_file = project.get("clip_scheme_file")
    if not clip_file or not Path(clip_file).exists():
        raise RuntimeError("没有剪辑方案文件，请先运行方案阶段")

    validate_count = project.get("validate_count", 0)
    max_retries = 3
    video_dir = Path(project["video_dir"])

    if validate_count >= max_retries:
        print(f"  [跳过] 已验证 {validate_count} 次，直接进入执行阶段")
        project["current_phase"] = "execute"
        save_project(project)
        return project

    if project.get("validated"):
        if Path(clip_file).exists():
            print("  [跳过] 方案已验证通过")
            project["current_phase"] = "execute"
            save_project(project)
            return project
        print(f"  [重做] 方案文件缺失，重新验证")

    if Path(clip_file).stat().st_size == 0:
        print("  ⚠ 方案文件为空，跳过验证直接进入执行阶段")
        project["validated"] = True
        project["current_phase"] = "execute"
        save_project(project)
        return project

    validate_prompt = Path("prompts/validate_prompt.txt").read_text(encoding="utf-8")

    print(f"  [验证] 发送剪辑方案文件到描述角色 Gemini 审核 ...")
    save_prompt(project, f"validate_round_{validate_count+1}", validate_prompt)

    response = gemini_send(
        validate_prompt,
        "planner", project, config,
        files=[clip_file],
    )
    save_response(project, f"validate_round_{validate_count+1}", {"response": response})

    first_line = response.strip().split("\n")[0] if response else ""
    is_valid = "符合" in first_line and "不符合" not in first_line

    if is_valid:
        print("  ✓ 方案验证通过：描述角色确认内容符合视频事实")
        project["validated"] = True
        project["current_phase"] = "execute"
        save_project(project)
    else:
        print(f"  ⚠ 方案验证未通过 (第 {validate_count + 1} 次)")
        print(f"    理由: {response[:200]}")

        print(f"  [重做] 发送反馈到运营 DeepSeek 重新制定方案 ...")
        old_scheme = Path(clip_file).read_text(encoding="utf-8")
        redo_message = (
            f"你之前制定的剪辑方案被审核为不符合视频实际内容。\n\n"
            f"原方案：\n{old_scheme}\n\n"
            f"审核反馈：\n{response}\n\n"
            f"请根据反馈重新制定一个更符合视频实际内容的方案。"
        )
        save_prompt(project, f"plan_redo_{validate_count+1}", redo_message)

        new_response = ds_send(redo_message, "operations", project, config)
        save_response(project, f"plan_redo_{validate_count+1}", {"response": new_response})

        if not new_response.strip():
            print("  ⚠ DeepSeek 返回空，保留原方案继续尝试")
            project["validate_count"] = validate_count + 1
            project["current_phase"] = "validate"
            save_project(project)
            print(f"  → 回到验证阶段（第 {validate_count + 2} 轮）")
            return project

        new_round = validate_count + 2
        new_clip_file = video_dir / "descriptions" / f"clip_scheme_redo_{new_round}.txt"
        new_clip_file.write_text(new_response, encoding="utf-8")
        project["clip_scheme_file"] = str(new_clip_file)
        project["clip_scheme_round"] = new_round

        from phases.plan import _parse_plans
        project["plans"] = _parse_plans(new_response)
        project["validate_count"] = validate_count + 1
        project["current_phase"] = "validate"
        save_project(project)
        print(f"  → 回到验证阶段重新审核（第 {new_round} 轮）")

    return project
