"""阶段2: 切片 — 场景检测 + 合并区块，完成后删除压缩文件"""

import shutil
from pathlib import Path

from utils.ffmpeg import scene_detect, create_chunks, get_video_info
from utils.project import save_project


def run(project: dict, config: dict) -> dict:
    """执行切片阶段"""
    compressed_list = project.get("compressed", [])
    video_dir = Path(project["video_dir"])
    segments_dir = video_dir / "segments"
    segments_dir.mkdir(exist_ok=True)
    slicing_cfg = config.get("slicing", {})
    fps = slicing_cfg.get("fps", 25)

    if not compressed_list:
        raise RuntimeError("没有压缩视频，请先运行压缩阶段")

    # 检查是否已有切片结果（断点续传）
    existing_segments = project.get("segments", [])
    if existing_segments:
        # 检查实际文件是否存在
        real_files = [s for s in existing_segments if Path(s).exists()]
        if len(real_files) == len(existing_segments):
            print(f"  [跳过] 已有 {len(existing_segments)} 个切片")
            return project
        else:
            print(f"  [重做] 部分切片文件缺失（{len(real_files)}/{len(existing_segments)}），重新切片")

    chunk_index = 1  # 全局顺序编号
    all_chunks = []
    all_times = {}

    for compressed_path in compressed_list:
        compressed_path = Path(compressed_path)
        print(f"\n  [处理] {compressed_path.name}")

        # 场景检测
        threshold = slicing_cfg.get("scene_threshold", 27.0)
        min_frames = slicing_cfg.get("chunk_min_sec", 180) * fps
        print(f"  [检测] 场景边界（adaptive, min-scene-len={min_frames}帧）")
        scenes = scene_detect(str(compressed_path), str(segments_dir),
                              threshold, min_frames)
        print(f"    检测到 {len(scenes)} 个场景边界")

        # 按 3-5 分钟合并为块
        chunk_min = slicing_cfg.get("chunk_min_sec", 180)
        chunk_max = slicing_cfg.get("chunk_max_sec", 300)
        print(f"  [合并] 合并为 {chunk_min}s-{chunk_max}s 的块...")
        chunks, times = create_chunks(
            str(compressed_path), str(segments_dir),
            scenes, chunk_min, chunk_max,
            start_index=chunk_index,  # 从全局序号开始
        )
        all_chunks.extend(chunks)
        all_times.update(times)
        chunk_index += len(chunks)

    # 保留压缩目录（供重跑复用）

    project["segments"] = all_chunks
    project["segment_times"] = all_times
    project["compressed"] = []
    project["current_phase"] = "describe"
    save_project(project)

    if project["originals"]:
        info = get_video_info(project["originals"][0])
        duration = float(info.get("format", {}).get("duration", 0))
        print(f"\n  ✓ 切片完成: {len(all_chunks)} 个块（总时长 {duration:.0f}s）")
        print(f"    片段已按顺序命名: scene_001 ~ scene_{len(all_chunks):03d}")
    else:
        print(f"\n  ✓ 切片完成: {len(all_chunks)} 个块")

    return project
