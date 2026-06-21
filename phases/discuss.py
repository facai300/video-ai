"""阶段3: 讨论 — 多角色讨论片段内容与制作建议"""

from pathlib import Path

from utils.gemini_api import chat_raw
from utils.project import save_project, save_prompt, save_response


def run(project: dict, config: dict) -> dict:
    """执行讨论阶段"""
    roles = config.get("roles", [])
    descriptions = project.get("descriptions", {})
    if not descriptions:
        raise RuntimeError("没有描述文档，请先运行描述阶段")

    # 描述文档文件（由 describe 阶段生成）
    desc_file = project.get("descriptions_file")
    if not desc_file or not Path(desc_file).exists():
        raise RuntimeError(f"描述文档文件不存在: {desc_file}")

    # 读取 prompt 模板
    round1_template = Path("prompts/discuss_round1.txt").read_text(encoding="utf-8")
    round2_template = Path("prompts/discuss_round2.txt").read_text(encoding="utf-8")

    discussions = project.get("discussions", {})

    for role in roles:
        name = role["name"]
        session_id = role["session_id"]
        prompt_file = Path(role["prompt_file"])
        role_prompt = prompt_file.read_text(encoding="utf-8")

        if name not in discussions:
            discussions[name] = {}

        # ---- 第一轮：附上描述文档文件，讨论哪些片段做成什么内容 ----
        if "round1" not in discussions.get(name, {}):
            print(f"  [讨论-第一轮] {name} ...")
            r1_prompt = round1_template.replace("{role_name}", name).replace("{descriptions}", "")
            full_prompt = f"{role_prompt}\n\n{r1_prompt}"
            save_prompt(project, f"discuss_{session_id}_round1", full_prompt)

            response = chat_raw(
                full_prompt,
                session_id=session_id,
                files=[desc_file],
            )
            save_response(project, f"discuss_{session_id}_round1", {"response": response})

            discussions.setdefault(name, {})["round1"] = response
            save_project(project)

        # ---- 第二轮：基于已有 session 上下文，给出具体建议 ----
        if "round2" not in discussions.get(name, {}):
            print(f"  [讨论-第二轮] {name} ...")
            r2_prompt = round2_template.replace("{role_name}", name)
            round1_content = discussions[name].get("round1", "")
            full_prompt = f"{role_prompt}\n\n第一轮讨论结果：\n{round1_content}\n\n{r2_prompt}"
            save_prompt(project, f"discuss_{session_id}_round2", full_prompt)

            response = chat_raw(full_prompt, session_id=session_id)
            save_response(project, f"discuss_{session_id}_round2", {"response": response})

            discussions[name]["round2"] = response
            save_project(project)

    project["discussions"] = discussions

    # 写出汇总的讨论文档（供方案阶段以文件形式上传）
    disc_lines = []
    for role_name, rounds in discussions.items():
        disc_lines.append(f"# {role_name}")
        for round_name, content in rounds.items():
            disc_lines.append(f"## {round_name}\n{content}\n")
    disc_content = "\n".join(disc_lines)
    disc_file = Path(project["project_dir"]) / "responses" / "discussions.md"
    disc_file.write_text(disc_content, encoding="utf-8")
    project["discussions_file"] = str(disc_file)

    project["current_phase"] = "plan"
    save_project(project)
    print(f"  ✓ 讨论完成: {len(roles)} 个角色各 2 轮 → {disc_file.name}")
    return project
