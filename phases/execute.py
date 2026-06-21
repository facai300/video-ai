"""阶段5: 执行 — 执行剪辑方案"""

import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

from utils.ffmpeg import run_command
from utils.gemini_api import chat_raw
from utils.project import save_project, save_prompt, save_response


def run(project: dict, config: dict) -> dict:
    """执行方案阶段"""
    plans = project.get("plans", [])
    if not plans:
        raise RuntimeError("没有方案需要执行")

    outputs = project.get("outputs", [])
    proj_dir = Path(project["project_dir"])
    output_dir = proj_dir / "output"
    output_dir.mkdir(parents=True, exist_ok=True)

    # 命令在项目根目录执行（原视频路径 projects/test/original/clip.mp4 等相对于此）
    exec_cwd = str(proj_dir.resolve().parent.parent) if not Path(proj_dir).is_absolute() else str(proj_dir)

    for i, plan in enumerate(plans):
        content_name = plan.get("content", f"方案_{i+1}")
        command = plan.get("plan", "")

        # 检查是否已执行成功
        existing = [o for o in outputs if o.get("content") == content_name and o.get("status") == "success"]
        if existing:
            print(f"  [跳过] {content_name} 已执行")
            continue

        if not command:
            print(f"  [跳过] {content_name} 无可执行命令")
            continue

        print(f"  [执行] {content_name}")
        # 自动修正 ffmpeg 命令（-to 挪到 -i 后面）
        fixed = _fix_command(command)
        if fixed != command:
            print(f"    ⚙ 已自动修正命令: -to 已移到 -i 后面")
            command = fixed
        print(f"    命令: {command}")
        print(f"    开始执行，最长等待 1800s...")

        planner_session = config["gemini_api"]["planner_session_id"]
        max_retries = 3
        success = False
        last_error = ""

        for attempt in range(max_retries):
            t0 = time.time()
            try:
                proc = subprocess.Popen(
                    command, shell=True, cwd=exec_cwd,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                )
                # 合并 stdout + stderr，独立线程读取
                output_buf = []
                last_progress = ""
                def _reader(fd, buf):
                    nonlocal last_progress
                    import select
                    while True:
                        r, _, _ = select.select([fd], [], [], 0.5)
                        if not r:
                            if proc.poll() is not None:
                                return
                            continue
                        chunk = os.read(fd, 4096)
                        if not chunk:
                            return
                        decoded = chunk.decode("utf-8", errors="replace")
                        buf.append(decoded)
                        for line in decoded.split("\n"):
                            ls = line.strip().strip("\r")
                            if ls:
                                last_progress = ls[-200:]
                                if any(k in ls.lower() for k in ("frame=", "time=", "error", "invalid")):
                                    print(f"    ⚙ {ls[:160]}")
                r1 = threading.Thread(target=_reader, args=(proc.stdout.fileno(), output_buf), daemon=True)
                r2 = threading.Thread(target=_reader, args=(proc.stderr.fileno(), output_buf), daemon=True)
                r1.start(); r2.start()

                proc.wait(timeout=1800)
                r1.join(timeout=3); r2.join(timeout=3)

                elapsed = time.time() - t0
                stdout_text = "".join(output_buf)
                result = subprocess.CompletedProcess(command, proc.returncode, stdout_text, "")
            except subprocess.TimeoutExpired:
                elapsed = time.time() - t0
                proc.kill()
                if last_progress:
                    last_error = f"命令执行超时（{elapsed:.0f}s）：{last_progress}"
                else:
                    last_error = f"命令执行超时（{elapsed:.0f}s）"
                print(f"    ⚠ 执行超时 (尝试 {attempt+1}/{max_retries}) — {elapsed:.0f}s")
                if last_progress:
                    print(f"    ⚠ 最后进度: {last_progress}")
                if attempt < max_retries - 1:
                    command = _retry_with_gemini(project, config, i, attempt, content_name, command, last_error)
                    plan["plan"] = command
                    continue
                break
            if result.returncode == 0:
                # 把生成的文件搬到 output 目录
                out_info = ""
                import glob as _glob
                for pattern in ("*.mp4", "*.jpg", "*.png", "*.gif"):
                    for f in _glob.glob(str(Path(exec_cwd) / pattern)):
                        src = Path(f)
                        if src.parent.resolve() == output_dir.resolve():
                            continue  # 已经在 output 里
                        dst = output_dir / src.name
                        shutil.move(str(src), str(dst))
                        size = dst.stat().st_size / 1024 / 1024
                        out_info += f" {dst.name}({size:.1f}MB)"
                if not out_info:
                    out_info = "（未找到输出文件）"
                outputs.append({
                    "content": content_name,
                    "command": command,
                    "output_path": str(output_dir),
                    "status": "success",
                })
                print(f"    ✓ 执行成功 ({elapsed:.0f}s →{out_info})")
                success = True
                break
            else:
                lines = stdout_text.strip().split("\n")
                # 真正的错误通常在最后（not found、Invalid、Error 等），忽略 libx264 统计行
                real_errors = [l for l in lines if any(k in l.lower() for k in (
                    "not found", "invalid", "error", "cannot", "aborting", "unknown",
                    "no such", "failed", "parsing"
                ))]
                error_lines = [l for l in lines if not l.startswith("[libx264") and not l.startswith("[aac")]
                last_error = "\n".join(real_errors[-10:])[-2000:] if real_errors else "\n".join(error_lines[-5:])[-2000:]
                print(f"    ⚠ 执行失败 (尝试 {attempt+1}/{max_retries}) — exit={result.returncode}, {elapsed:.0f}s")
                print(f"    错误: {last_error}")

                if attempt < max_retries - 1:
                    command = _retry_with_gemini(project, config, i, attempt, content_name, command, last_error)
                    plan["plan"] = command

        if not success:
            outputs.append({
                "content": content_name,
                "command": command,
                "error": last_error,
                "status": "failed",
            })
            print(f"    ✗ {content_name}: 执行失败（已重试 {max_retries} 次，最后错误: {last_error[:80]}）")

    project["outputs"] = outputs
    project["current_phase"] = "review"
    save_project(project)
    print(f"  ✓ 执行完成: {len(outputs)} 个方案")
    return project


def _retry_with_gemini(project: dict, config: dict, plan_idx: int, attempt: int,
                       content_name: str, command: str, error: str) -> str:
    """将错误送回 gemini 重新生成命令"""
    planner_session = config["gemini_api"]["planner_session_id"]
    fix_prompt = (
        f"上一个方案执行失败，请修正后重新输出。\n\n"
        f"内容: {content_name}\n"
        f"上次命令: {command}\n"
        f"错误: {error}\n\n"
        f"注意：filter_complex 不能同时接收视频流和音频流作为输入！\n"
        f"务必把视频滤镜（trim/setpts/eq/boxblur/fade）和音频滤镜（atrim/asetpts/atempo）分开写。\n"
        f"正确写法：\n"
        f'  [v1]trim=start=10:end=20,setpts=PTS-STARTPTS[v1_f];\n'
        f'  [a1]atrim=start=10:end=20,asetpts=PTS-STARTPTS[a1_f];\n'
        f'错误写法（不要这样）：\n'
        f'  [v1][a1]atrim=...  ← 不能把 video 和 audio 同时输入一个滤镜\n\n'
        f"请严格按原格式输出 JSON：\n"
        f'{{"content": "{content_name}", "plan": "修正后的命令行"}}\n'
        f"注意使用绝对路径访问源文件：{project.get('originals', [''])[0]}"
    )
    save_prompt(project, f"execute_retry_{plan_idx+1}_attempt_{attempt+1}", fix_prompt)
    retry_response = chat_raw(fix_prompt, session_id=planner_session)
    save_response(project, f"execute_retry_{plan_idx+1}_attempt_{attempt+1}", {"response": retry_response})
    return _extract_command(retry_response)


def _extract_command(response: str) -> str:
    """从 gemini 响应中提取可执行命令"""
    text = response.strip()

    # 去掉 markdown 代码块标记
    if text.startswith("```"):
        # 去掉第一行（```json 或 ```）
        first_nl = text.find("\n")
        if first_nl != -1:
            text = text[first_nl + 1:]
    if text.endswith("```"):
        text = text[:-3].rstrip()
    text = text.strip()

    # 尝试解析 JSON
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            if "plan" in data:
                return data["plan"]
            if "plans" in data and isinstance(data["plans"], list) and len(data["plans"]) > 0:
                return data["plans"][0].get("plan", text)
    except json.JSONDecodeError:
        pass

    # 不是 JSON，直接当命令返回
    return text


def _fix_command(cmd: str) -> str:
    """修正 ffmpeg 命令中常见的语法问题"""
    import re

    # 修正 ffmpeg 拼写错误
    cmd = cmd.replace("ffmpegs ", "ffmpeg ").replace("ffmpegs", "ffmpeg ")

    # 在缺失 && 的地方自动插入（多个命令连在一起时）
    cmd = re.sub(r"\.(mp4|ts|mov|avi|mkv|txt) +(ffmpeg|echo|rm)\b", r".\1 && \2", cmd)

    # 对 && 分隔的多条命令分别处理
    parts = cmd.split(" && ")
    fixed = []
    for part in parts:
        part = part.strip()
        if part.startswith("ffmpeg") or "/ffmpeg" in part:
            part = _fix_ffmpeg_order(part)
        fixed.append(part)
    return " && ".join(fixed)


def _fix_ffmpeg_order(cmd: str) -> str:
    """把 -to 从 -i 前面挪到后面"""
    import re

    to_match = re.search(r'-to\s+([\d:.]+)', cmd)
    if not to_match:
        return cmd

    i_pos = cmd.find(" -i ")
    to_pos = cmd.find("-to ")

    if i_pos == -1 or to_pos == -1 or to_pos > i_pos:
        return cmd

    to_arg = to_match.group(0)

    # 删掉 -i 前面的 -to 及其值
    before_i = cmd[:i_pos]
    before_i_clean = before_i.replace(to_arg, "", 1).strip()
    after_i = cmd[i_pos:]

    # 找到 -i 后面第一个空格后的位置（输入文件名之后）
    # after_i 格式: -i input.mp4 -vf "eq=..." out.mp4
    parts = after_i.split(None, 2)  # ["-i", "input.mp4", "-vf ... out.mp4"]
    if len(parts) >= 3:
        cmd_fixed = before_i_clean + " " + parts[0] + " " + parts[1] + " " + to_arg + " " + parts[2]
    elif len(parts) == 2:
        cmd_fixed = before_i_clean + " " + parts[0] + " " + parts[1] + " " + to_arg
    else:
        cmd_fixed = before_i_clean + " " + after_i + " " + to_arg

    # 清理多余空格
    return " ".join(cmd_fixed.split())
