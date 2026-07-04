"""阶段1: 压缩 — 扫描原视频目录，逐个压缩到 compressed/"""

from pathlib import Path

from utils.ffmpeg import compress_video
from utils.project import save_project


def run(project: dict, config: dict) -> dict:
    """执行压缩阶段"""
    originals = project.get("originals", [])
    video_dir = Path(project["video_dir"])
    compressed_dir = video_dir / "compressed"
    compressed_dir.mkdir(exist_ok=True)
    slicing_cfg = config.get("slicing", {})

    if not originals:
        raise RuntimeError("没有找到原始视频")

    compressed_list = project.get("compressed", [])
    # 如果已经有压缩记录，跳过
    if compressed_list:
        print(f"  [跳过] 已有 {len(compressed_list)} 个压缩文件")
        return project

    for orig in originals:
        orig_path = Path(orig)
        compressed_path = str(compressed_dir / orig_path.name)
        print(f"  [压缩] {orig_path.name} → {compressed_path}")
        compress_video(orig, compressed_path, slicing_cfg)
        compressed_list.append(compressed_path)

    project["compressed"] = compressed_list
    project["current_phase"] = "slice"
    save_project(project)

    print(f"  ✓ 压缩完成: {len(compressed_list)} 个视频 → {compressed_dir}")
    return project
