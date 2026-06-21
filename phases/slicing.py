"""阶段1: 切片 — 压缩视频 + 场景检测 + 按 3-5 分钟合并区块"""

from pathlib import Path

from utils.ffmpeg import compress_video, scene_detect, create_chunks, get_video_info
from utils.project import save_project


def run(project: dict, config: dict) -> dict:
    """执行切片阶段"""
    proj_dir = Path(project["project_dir"])
    slicing_cfg = config.get("slicing", {})
    originals = project.get("originals", [])
    fps = slicing_cfg.get("fps", 25)

    if not originals:
        raise RuntimeError("没有找到原始视频")

    # 视频原始信息
    info = get_video_info(originals[0])
    duration = float(info.get("format", {}).get("duration", 0))

    compressed_list = []
    all_chunks = []
    all_times = {}

    for orig in originals:
        orig_path = Path(orig)
        # 压缩
        compressed_path = str(proj_dir / "compressed" / orig_path.name)
        print(f"  [压缩] {orig} → {compressed_path}")
        compress_video(orig, compressed_path, slicing_cfg)
        compressed_list.append(compressed_path)

        # 场景检测（只检测不切分）
        threshold = slicing_cfg.get("scene_threshold", 27.0)
        min_frames = slicing_cfg.get("chunk_min_sec", 180) * fps
        print(f"  [检测] 场景边界（adaptive, min-scene-len={min_frames}帧）")
        scenes = scene_detect(compressed_path, str(proj_dir / "segments"),
                              threshold, min_frames)
        print(f"    检测到 {len(scenes)} 个场景边界")

        # 按 3-5 分钟合并为块
        chunk_min = slicing_cfg.get("chunk_min_sec", 180)
        chunk_max = slicing_cfg.get("chunk_max_sec", 300)
        segments_dir = proj_dir / "segments"
        print(f"  [合并] 合并为 {chunk_min}s-{chunk_max}s 的块...")
        chunks, times = create_chunks(compressed_path, str(segments_dir),
                                      scenes, chunk_min, chunk_max)
        all_chunks.extend(chunks)
        all_times.update(times)

    project["compressed"] = compressed_list
    project["segments"] = all_chunks
    project["segment_times"] = all_times
    project["current_phase"] = "describe"
    save_project(project)

    print(f"  ✓ 切片完成: {len(all_chunks)} 个块（总时长 {duration:.0f}s）")
    return project
