"""阶段6: 审核 — 角色审核 + 迭代改进"""

from pathlib import Path

from utils.gemini_api import chat_raw
from utils.project import save_project, save_prompt, save_response


def run(project: dict, config: dict) -> dict:
    """执行审核阶段"""
    max_rounds = config.get("review", {}).get("max_rounds", 3)
    review_count = project.get("review_count", 0)

    if review_count >= max_rounds:
        print(f"  已达到最大审核次数 ({max_rounds})，审核结束")
        project["current_phase"] = "done"
        save_project(project)
        return project

    roles = config.get("roles", [])
    discussions = project.get("discussions", {})
    outputs = project.get("outputs", [])
    planner_session = config["gemini_api"]["planner_session_id"]

    review_template = Path("prompts/review_prompt.txt").read_text(encoding="utf-8")

    # 汇总输出视频信息
    output_desc = "\n".join(
        f"- {o.get('content', '未知')}: {o.get('status', '未知')}"
        for o in outputs
    )

    all_reviews = {}
    needs_improvement = False
    improvement_suggestions = []

    for role in roles:
        name = role["name"]
        session_id = role["session_id"]
        prompt_file = Path(role["prompt_file"])
        role_prompt = prompt_file.read_text(encoding="utf-8")

        # 该角色的讨论内容
        role_discussion = discussions.get(name, {})
        discussion_content = "\n".join(f"[{k}]\n{v}" for k, v in role_discussion.items())

        print(f"  [审核] {name} ...")

        full_prompt = (
            f"{role_prompt}\n\n"
            f"{review_template}"
            f"\n\n生成的视频内容：\n{output_desc}"
            f"\n\n之前的讨论内容：\n{discussion_content}"
        )
        save_prompt(project, f"review_{session_id}_round_{review_count+1}", full_prompt)

        response = chat_raw(full_prompt, session_id=session_id)
        save_response(project, f"review_{session_id}_round_{review_count+1}", {"response": response})

        all_reviews[name] = response

        # 解析审核结果
        if "是" in response.split("\n")[0] if response else "":
            needs_improvement = True
        # 提取建议
        for line in response.split("\n"):
            if "完善建议" in line:
                suggestion = line.replace("完善建议", "").strip()
                improvement_suggestions.append(f"{name}: {suggestion}")

    if needs_improvement and review_count < max_rounds - 1:
        print(f"  [迭代] 需要完善，开始第 {review_count + 2} 轮")

        # 将改进意见追加到 discussions
        for role_name, review_result in all_reviews.items():
            project["discussions"].setdefault(role_name, {})
            project["discussions"][role_name][f"review_{review_count+1}"] = review_result

        # 将改进意见汇总，追加到 planner session
        improvement_text = "\n".join(improvement_suggestions) if improvement_suggestions else "需要全面完善"
        improve_prompt = (
            f"以下是对上一轮生成的视频的审核意见，请据此重新制定方案：\n\n"
            f"{improvement_text}\n\n"
            f"请重新输出方案 JSON，仅输出 JSON 不要 markdown。"
        )
        save_prompt(project, f"improvement_round_{review_count+1}", improve_prompt)
        chat_raw(improve_prompt, session_id=planner_session)

        project["review_count"] = review_count + 1
        project["current_phase"] = "plan"  # 回到方案阶段
        save_project(project)
        print(f"  → 返回方案阶段重新生成（已迭代 {review_count + 1}/{max_rounds}）")
    else:
        print(f"  ✓ 审核通过（或已达最大迭代次数）")
        project["current_phase"] = "done"
        save_project(project)

    return project
