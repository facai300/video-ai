"""项目文件管理 — 读写 JSON 项目状态"""

import json
import shutil
from pathlib import Path


def create_project(video_dir: str, base_dir: str = "projects") -> dict:
    """根据视频目录创建项目，返回项目数据结构"""
    video_dir = Path(video_dir)
    name = video_dir.name
    proj_dir = Path(base_dir) / name

    # 创建子目录
    for sub in ["original", "compressed", "segments", "prompts", "responses", "output"]:
        (proj_dir / sub).mkdir(parents=True, exist_ok=True)

    # 复制原视频
    video_files = sorted(video_dir.glob("*"))
    originals = []
    for vf in video_files:
        if vf.is_file():
            dst = proj_dir / "original" / vf.name
            shutil.copy2(str(vf), str(dst))
            originals.append(str(dst))

    project = {
        "project_name": name,
        "video_dir": str(video_dir),
        "project_dir": str(proj_dir),
        "originals": originals,
        "compressed": [],
        "segments": [],
        "descriptions": {},
        "discussions": {},
        "plans": [],
        "outputs": [],
        "review_count": 0,
        "current_phase": "slicing",
    }
    save_project(project)
    return project


def save_project(project: dict):
    """保存项目文件"""
    path = Path(project["project_dir"]) / "project.json"
    with open(path, "w", encoding="utf-8") as f:
        json.dump(project, f, ensure_ascii=False, indent=2)


def load_project(project_name: str, base_dir: str = "projects") -> dict:
    """加载已有项目"""
    path = Path(base_dir) / project_name / "project.json"
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_prompt(project: dict, phase: str, content: str):
    """保存发出的 prompt 到项目目录"""
    path = Path(project["project_dir"]) / "prompts" / f"{phase}_request.txt"
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)


def save_response(project: dict, phase: str, response: dict):
    """保存 API 响应到项目目录"""
    path = Path(project["project_dir"]) / "responses" / f"{phase}_response.json"
    with open(path, "w", encoding="utf-8") as f:
        json.dump(response, f, ensure_ascii=False, indent=2)
