"""阶段4: 解说 — 描述文档 → 解说 DeepSeek → 解说词文件"""

from pathlib import Path

from utils.deepseek_api import send_with_tracking as ds_send
from utils.project import save_project, save_prompt, save_response


def run(project: dict, config: dict) -> dict:
    """执行解说阶段（只生成解说词文本，TTS 在 execute 阶段做）"""
    video_dir = Path(project["video_dir"])
    desc_file = project.get("descriptions_file")

    if not desc_file or not Path(desc_file).exists():
        desc_summary = video_dir / "descriptions" / "descriptions.md"
        if desc_summary.exists():
            desc_file = str(desc_summary)
            project["descriptions_file"] = desc_file
        else:
            raise RuntimeError("没有描述文档，请先运行描述阶段")

    if project.get("narration_file"):
        print(f"  [跳过] 解说已生成")
        return project

    narration_prompt = Path("prompts/narration_deepseek.txt").read_text(encoding="utf-8")
    user_message = "请根据附件中的视频描述文档，生成一份解说词。"

    save_prompt(project, "narration_deepseek", user_message)

    print("  [解说] 发送描述文档给解说 DeepSeek ...")
    response = ds_send(
        user_message,
        "narration", project, config,
        files=[desc_file],
        system_prompt=narration_prompt,
    )
    save_response(project, "narration_deepseek", {"response": response})

    # 保存解说词文件
    narration_file = video_dir / "descriptions" / "narration.txt"
    narration_file.write_text(response, encoding="utf-8")
    project["narration_file"] = str(narration_file)
    print(f"  ✓ 解说词已生成 → {narration_file.name}")

    project["current_phase"] = "plan"
    save_project(project)
    return project
