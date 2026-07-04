"""项目文件管理 — 原地工作模式（在视频源目录内操作）"""

import json
import shutil
from pathlib import Path

# 支持的视频扩展名
VIDEO_EXTENSIONS = {".mp4", ".mov", ".avi", ".mkv", ".webm", ".flv", ".mts", ".m2ts"}


def scan_video_files(video_dir: Path) -> list[str]:
    """扫描目录内的视频文件"""
    files = []
    for ext in VIDEO_EXTENSIONS:
        files.extend(video_dir.glob(f"*{ext}"))
        files.extend(video_dir.glob(f"*{ext.upper()}"))
    return sorted(str(f) for f in files if f.is_file())


def create_project(video_dir: str) -> dict:
    """在视频源目录内创建项目，返回项目数据结构

    不再复制原视频到 projects/ 目录，直接在源目录下创建子目录。
    """
    video_dir = Path(video_dir).resolve()
    if not video_dir.is_dir():
        raise NotADirectoryError(f"目录不存在: {video_dir}")

    # 在视频目录内创建子目录
    for sub in ["compressed", "segments", "descriptions", "discussions", "output", "prompts"]:
        (video_dir / sub).mkdir(exist_ok=True)

    # 扫描原视频文件
    originals = scan_video_files(video_dir)

    project = {
        "project_name": video_dir.name,
        "video_dir": str(video_dir),
        "originals": originals,
        "compressed": [],
        "segments": [],
        "segment_times": {},
        "descriptions": {},
        "discussions": {},
        "plans": [],
        "outputs": [],
        "review_count": 0,
        "current_phase": "compress",
    }
    save_project(project)
    print(f"  📁 项目目录: {video_dir}")
    print(f"  🎬 原始视频: {len(originals)} 个")
    return project


def save_project(project: dict):
    """保存项目状态到 video_dir/project.json"""
    path = Path(project["video_dir"]) / "project.json"
    with open(path, "w", encoding="utf-8") as f:
        json.dump(project, f, ensure_ascii=False, indent=2)


def load_project(video_dir: str) -> dict:
    """从视频目录加载已有项目"""
    path = Path(video_dir) / "project.json"
    if not path.exists():
        raise FileNotFoundError(f"项目文件不存在: {path}")
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_prompt(project: dict, phase: str, content: str):
    """保存发出的 prompt 到 video_dir/prompts/"""
    path = Path(project["video_dir"]) / "prompts" / f"{phase}_request.txt"
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)


def save_response(project: dict, phase: str, response: dict):
    """保存 API 响应到 video_dir/prompts/"""
    path = Path(project["video_dir"]) / "prompts" / f"{phase}_response.json"
    with open(path, "w", encoding="utf-8") as f:
        json.dump(response, f, ensure_ascii=False, indent=2)
