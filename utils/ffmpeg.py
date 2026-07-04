"""FFmpeg 封装"""

import csv
import json
import subprocess
import time
from pathlib import Path


def compress_video(input_path: str, output_path: str, config: dict) -> bool:
    """压缩视频到 720p H.264 AAC"""
    cmd = [
        "ffmpeg", "-i", input_path,
        "-c:v", config.get("video_codec", "libx264"),
        "-vf", "scale=-2:720",
        "-r", str(config.get("fps", 25)),
        "-b:v", config.get("video_bitrate", "1000k"),
        "-c:a", config.get("audio_codec", "aac"),
        "-b:a", config.get("audio_bitrate", "128k"),
        "-y", output_path,
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"压缩失败: {result.stderr}")
    return True


def scene_detect(input_path: str, output_dir: str, threshold: float = 27.0,
                 min_scene_len_frames: int = 0) -> dict:
    """检测场景边界，返回 {序号: {start_sec, end_sec, start_tc, end_tc, duration}}

    使用 detect-adaptive 更智能地检测，不生成视频文件。
    """
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    input_name = Path(input_path).stem

    cmd = [
        "scenedetect",
        "-i", input_path,
        "-o", str(output_dir),
        "detect-adaptive", "-t", str(threshold),
    ]
    if min_scene_len_frames > 0:
        cmd.extend(["--min-scene-len", str(min_scene_len_frames)])
    cmd.append("list-scenes")

    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"场景检测失败: {result.stderr}")

    # 解析 CSV 时间码文件
    csv_file = output_dir / f"{input_name}-Scene-List.csv"
    scenes = {}
    if csv_file.exists():
        with open(csv_file, newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                num = int(row["Scene Number"])
                start_sec = float(row["Start Time (seconds)"])
                end_sec = float(row["End Time (seconds)"])
                scenes[num] = {
                    "start_sec": start_sec,
                    "end_sec": end_sec,
                    "start_tc": row["Start Timecode"],
                    "end_tc": row["End Timecode"],
                    "duration": round(end_sec - start_sec, 3),
                }

    return scenes


def create_chunks(input_path: str, output_dir: str, scenes: dict,
                  chunk_min_sec: int = 180, chunk_max_sec: int = 300,
                  start_index: int = 1) -> tuple:
    """将场景合并为 3-5 分钟的块，从视频切出块文件

    使用 -copyts 保留原始时间戳，确保切片的 PTS 与源视频对齐。
    start_index: 起始序号（支持跨文件全局顺序命名）。

    返回: (块路径列表, {块名: {start_sec, end_sec, ...}})
    """
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    if not scenes:
        # 没有检测到场景变化 → 按 chunk_max_sec 等分
        info = get_video_info(input_path)
        dur = float(info.get("format", {}).get("duration", 0))
        scenes = {}
        for i, start in enumerate(range(0, int(dur), chunk_max_sec)):
            end = min(start + chunk_max_sec, dur)
            scenes[i + 1] = {"start_sec": start, "end_sec": end, "duration": round(end - start, 3)}

    # 将场景分组合并为块
    scene_list = sorted(scenes.values(), key=lambda s: s["start_sec"])
    total_scenes = len(scene_list)

    chunk_info = []
    group_start = 0  # 索引
    group_end = 0

    while group_start < total_scenes:
        # 至少包含一个场景
        acc_duration = 0
        group_end = group_start

        while group_end < total_scenes:
            s = scene_list[group_end]
            # 如果当前场景本身已超过最大时长，单独成块
            if group_end == group_start and s["duration"] >= chunk_max_sec:
                group_end += 1
                break
            # 加上这个场景会不会超过最大值？
            if acc_duration + s["duration"] > chunk_max_sec and acc_duration >= chunk_min_sec:
                break  # 够了，已经满足最低时长
            acc_duration += s["duration"]
            group_end += 1

        # 如果到了末尾但还不够最短时长，并入上一块
        if group_end == group_start:
            group_end = group_start + 1

        start_scene = scene_list[group_start]
        end_scene = scene_list[min(group_end - 1, total_scenes - 1)]
        chunk_start = start_scene["start_sec"]
        chunk_end = end_scene["end_sec"]
        chunk_duration = round(chunk_end - chunk_start, 3)

        chunk_info.append({
            "start_sec": chunk_start,
            "end_sec": chunk_end,
            "start_tc": _sec_to_timecode(chunk_start),
            "end_tc": _sec_to_timecode(chunk_end),
            "duration": chunk_duration,
        })
        group_start = group_end

    # 切出块文件（修正时间戳对齐）
    chunk_paths = []
    chunk_times = {}
    for idx, info in enumerate(chunk_info):
        name = f"scene_{start_index + idx:03d}"
        out_path = str(output_dir / f"{name}.mp4")

        # 使用 -copyts 保留源文件时间戳，确保 PTS 与源视频对齐
        # -ss 放在 -i 前（快速 seek），-to 为源文件绝对时间戳
        cmd = [
            "ffmpeg",
            "-ss", str(info["start_sec"]),
            "-i", input_path,
            "-to", str(info["end_sec"]),
            "-c", "copy",
            "-copyts",
            "-avoid_negative_ts", "make_zero",
            "-y", out_path,
        ]
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
            raise RuntimeError(f"切块失败 ({name}): {result.stderr}")

        chunk_paths.append(out_path)
        chunk_times[name] = info
        print(f"    [{name}] {info['start_tc']} → {info['end_tc']}  ({info['duration']}s) [时间戳对齐]")

    return chunk_paths, chunk_times


def _sec_to_timecode(sec: float) -> str:
    """将秒数转为 HH:MM:SS.mmm 格式"""
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = sec % 60
    return f"{h:02d}:{m:02d}:{s:06.3f}"


def get_video_info(input_path: str) -> dict:
    """获取视频元信息（时长、分辨率等）"""
    cmd = [
        "ffprobe", "-v", "quiet",
        "-print_format", "json",
        "-show_format", "-show_streams",
        input_path,
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"获取视频信息失败: {result.stderr}")
    return json.loads(result.stdout)


def download_m3u8(url: str, output_dir: str, progress_cb: callable = None) -> str:
    """下载 m3u8 流为 mp4，返回 mp4 路径

    progress_cb(line) 会在每行 ffmpeg 输出时调用（含进度信息）
    """
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    output_path = str(out / "input.mp4")

    cb = progress_cb or (lambda _: None)
    cb(f"  [下载] {url}")
    cb(f"     → {output_path}")

    cmd = [
        "ffmpeg", "-i", url,
        "-c", "copy",
        "-bsf:a", "aac_adtstoasc",
        "-stats",  # 强制输出进度信息
        "-y", output_path,
    ]
    # 用 Popen 实时读取进度
    import subprocess as _sp
    proc = _sp.Popen(cmd, stdout=_sp.PIPE, stderr=_sp.STDOUT, text=True, bufsize=1)
    last_progress = ""
    last_heartbeat = time.time()
    for line in proc.stdout or []:
        line = line.strip()
        # 显示所有含进度/时间/错误的信息
        if line and ("frame=" in line or "time=" in line or "error" in line.lower()
                     or "Input" in line or "Duration" in line
                     or "speed=" in line or "bitrate=" in line):
            cb(f"  {line[:160]}")
            last_progress = line
        # 长时间无输出时，发送心跳
        if time.time() - last_heartbeat > 10:
            cb(f"  ⏳ 下载中 ...（{int(time.time() - last_heartbeat)}s 无进度）")
            last_heartbeat = time.time()
    proc.wait()

    if proc.returncode != 0:
        error = last_progress or "未知错误"
        raise RuntimeError(f"m3u8 下载失败: {error}")
    cb(f"  ✓ 下载完成: {output_path}")
    return output_path


def is_m3u8_url(path: str) -> bool:
    """判断输入是否为 m3u8 流地址"""
    return path.startswith("http") and ".m3u8" in path.lower()


def run_command(cmd: str, cwd: str = None, timeout: int = 1800) -> subprocess.CompletedProcess:
    """执行任意剪辑命令，默认 10 分钟超时"""
    return subprocess.run(cmd, shell=True, capture_output=True, text=True, cwd=cwd, timeout=timeout)
