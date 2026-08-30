"""阶段6: 执行 — 剪辑方案文件发给剪辑师 Gemini → 执行 → 出错送修复 DeepSeek"""

import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

from utils.gemini_api import send_with_tracking as gemini_send
from utils.deepseek_api import send_with_tracking as ds_send
from utils.project import save_project, save_prompt, save_response

COMMANDS_LOG = "commands_log.json"


def _load_commands_log(project: dict) -> list:
    log_path = Path(project["video_dir"]) / COMMANDS_LOG
    if log_path.exists():
        try:
            return json.loads(log_path.read_text(encoding="utf-8"))
        except Exception:
            return []
    return []


def _append_command_log(project: dict, entry: dict):
    log_path = Path(project["video_dir"]) / COMMANDS_LOG
    log = _load_commands_log(project)
    log.append(entry)
    log_path.write_text(json.dumps(log, ensure_ascii=False, indent=2), encoding="utf-8")


def run(project: dict, config: dict) -> dict:
    """执行阶段"""
    plans = project.get("plans", [])
    if not plans:
        raise RuntimeError("没有方案需要执行")

    video_dir = Path(project["video_dir"])
    output_dir = video_dir / "output"
    output_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path("/tmp") / f"video_ai_{project.get('project_name', 'output')}"
    tmp_dir.mkdir(parents=True, exist_ok=True)

    outputs = project.get("outputs", [])
    exec_cwd = str(video_dir)

    editor_prompt = Path("prompts/editor_prompt.txt").read_text(encoding="utf-8")
    fixer_prompt = Path("prompts/fixer_prompt.txt").read_text(encoding="utf-8")

    # 附件：剪辑方案 + 解说文案（音轨由剪辑命令生成）
    clip_scheme_file = project.get("clip_scheme_file")
    narration_file = project.get("narration_file")
    attach_files = []
    if clip_scheme_file and Path(clip_scheme_file).exists():
        attach_files.append(clip_scheme_file)
    if narration_file and Path(narration_file).exists():
        attach_files.append(narration_file)

    for i, plan in enumerate(plans):
        from phases.plan import plan_content_name, plan_to_text
        content_name = plan_content_name(plan)
        plan_text = plan_to_text(plan)

        existing = [o for o in outputs if o.get("content") == content_name and o.get("status") == "success"]
        if existing:
            # 检查输出目录是否有文件
            out_dir = Path(existing[0].get("output_path", ""))
            if out_dir.exists() and any(out_dir.iterdir()):
                print(f"  [跳过] {content_name} 已执行")
                continue
            print(f"  [重做] {content_name} 输出文件缺失，重新执行")

        if not plan_text and not clip_scheme_file:
            print(f"  [跳过] {content_name} 无内容")
            continue

        # ====== 1. 发送方案到剪辑师 Gemini 生成命令行 ======
        print(f"\n  [生成命令] {content_name} ...")

        originals = project.get("originals", [])
        source_info = "\n".join(f"    {i+1}. {o}" for i, o in enumerate(originals))
        segment_times = project.get("segment_times", {})
        times_text = "\n".join(
            f"    {name}: {t.get('start_tc','?')} → {t.get('end_tc','?')} ({t.get('duration','?')}s)"
            for name, t in sorted(segment_times.items())
        ) if segment_times else "    无片段时间信息（直接使用源视频全程）"

        user_message = (
            f"{editor_prompt}\n\n"
            f"剪辑方案见附件文件。\n\n"
            f"源视频：\n{source_info}\n\n"
            f"片段时间（以源视频为准）：\n{times_text}\n\n"
            f"解说文案见附件，需要根据文案内容生成旁白音轨并接入视频。"
            f"命令中需包含用 moss-tts-nano 或 ffmpeg 生成语音的步骤。\n\n"
            f"中间产物放临时目录：{tmp_dir}"
        )
        save_prompt(project, f"editor_{i+1}", user_message)

        command_response = gemini_send(
            user_message,
            "planner", project, config,
            files=attach_files if attach_files else None,
        )
        save_response(project, f"editor_{i+1}", {"response": command_response})

        # 提取命令：跳过 Python 和内部元数据，优先取 bash
        from utils.command_extractor import extract_clean_command
        command = extract_clean_command(command_response)
        if not command:
            print(f"    ✗ 无法提取命令，Gemini 返回空")
            outputs.append({"content": content_name, "error": "无法提取命令", "status": "failed"})
            continue
        print(f"    ↪ 提取到 {len(command)} 字符的命令")

        # ====== 自动发送修复师检查 ======
        if command.strip():
            fixer_check_msg = fixer_prompt.replace("{error}", "请检查以下命令是否有语法或路径错误").replace("{command}", command)
            save_prompt(project, f"auto_fix_{i+1}", fixer_check_msg)
            fixer_response = ds_send(fixer_check_msg, "fixer", project, config)
            save_response(project, f"auto_fix_{i+1}", {"response": fixer_response})
            from utils.command_extractor import extract_clean_command as fix_extract
            fixer_fixed = fix_extract(fixer_response)
            if fixer_fixed and fixer_fixed != command and len(fixer_fixed) > 50:
                command = fixer_fixed
                print(f"    ✓ 修复师已优化命令 ({len(command)} 字符)")
            else:
                print(f"    ⚠ 修复师无改动，保持原命令")

        # ====== 用户审核命令（文件信号） ======
        from utils.pipeline_state import save_pending_command, wait_for_decision
        save_pending_command(video_dir, command, content_name, i,
                             str(clip_scheme_file) if clip_scheme_file else "")
        print(f"    ⏳ 等待用户审核命令（见 Web UI）...")
        approved, approved_cmd = wait_for_decision(str(video_dir))
        if approved and approved_cmd:
            command = approved_cmd
            print(f"    ✓ 用户已批准命令")
        else:
            print(f"    ↻ 用户驳回命令，发送到修复 DeepSeek ...")
            command = _fix_with_deepseek(fixer_prompt, content_name, command, "用户驳回",
                                         project, config, f"editor_retry_{i+1}")
            print(f"    ✓ 修复后命令: {command[:160]}...")


        _append_command_log(project, {
            "type": "command_generated",
            "content": content_name,
            "plan_index": i,
            "command": command,
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        })

        # ====== 2. 执行命令（最多重试 3 次）=======
        max_retries = 3
        success = False
        last_error = ""

        for attempt in range(max_retries):
            t0 = time.time()
            try:
                # 写入临时脚本执行，避免 shell 特殊字符问题
                script_path = os.path.join(tmp_dir, f"run_cmd_{i}_{attempt}.sh")
                os.makedirs(os.path.dirname(script_path), exist_ok=True)
                with open(script_path, "w") as sh:
                    header = (
                        "#!/bin/bash\nset -e\n"
                        "PATH=/home/erpao/video-ai/venv/bin:$PATH\n"
                        "export HF_ENDPOINT=https://hf-mirror.com\n"
                    )
                    # 出网代理：moss-tts-nano 等需要联网下载 HuggingFace 模型
                    proxy = (config.get("proxy") or {}).get("http", "").strip()
                    if proxy:
                        header += f'export http_proxy="{proxy}"\nexport https_proxy="{proxy}"\n'
                    sh.write(header)
                    sh.write(command)
                os.chmod(script_path, 0o755)
                proc = subprocess.Popen(
                    ["/bin/bash", script_path], cwd=exec_cwd,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                )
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
                last_error = f"命令执行超时（{elapsed:.0f}s）：{last_progress}" if last_progress else f"命令执行超时（{elapsed:.0f}s）"
                print(f"    ⚠ 超时 (尝试 {attempt+1}/{max_retries})")
                _append_command_log(project, {
                    "type": "execution_timeout",
                    "content": content_name,
                    "plan_index": i,
                    "attempt": attempt + 1,
                    "command": command,
                    "elapsed_sec": round(elapsed, 1),
                    "last_error": last_error,
                    "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
                })
                if attempt < max_retries - 1:
                    command = _fix_with_deepseek(fixer_prompt, content_name, command, last_error,
                                                  project, config, f"execute_retry_{i+1}_attempt_{attempt+1}")
                    # 修复后的命令也交给用户审核
                    from utils.pipeline_state import save_pending_command, wait_for_decision
                    save_pending_command(video_dir, command, content_name + "(修复)", i,
                                         str(clip_scheme_file) if clip_scheme_file else "")
                    print(f"    ⏳ 等待用户审核修复后的命令...")
                    approved, approved_cmd = wait_for_decision(str(video_dir))
                    if approved and approved_cmd:
                        command = approved_cmd
                        print(f"    ✓ 用户已批准修复命令")
                    else:
                        print(f"    ↻ 用户驳回修复命令，继续尝试")
                    continue
                break

            if result.returncode == 0:
                out_info = ""
                for pattern in ("*.mp4", "*.jpg", "*.png", "*.gif"):
                    for f in sorted(tmp_dir.glob(pattern)):
                        dst = output_dir / f.name
                        shutil.move(str(f), str(dst))
                        size = dst.stat().st_size / 1024 / 1024
                        out_info += f" {dst.name}({size:.1f}MB)"
                if not out_info:
                    for pattern in ("*.mp4",):
                        for f in sorted(video_dir.glob(pattern)):
                            if f.parent.resolve() == output_dir.resolve():
                                continue
                            # 排除原视频
                            if str(f) in project.get("originals", []):
                                continue
                            dst = output_dir / f.name
                            shutil.move(str(f), str(dst))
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
                _append_command_log(project, {
                    "type": "execution_success",
                    "content": content_name,
                    "plan_index": i,
                    "attempt": attempt + 1,
                    "command": command,
                    "elapsed_sec": round(elapsed, 1),
                    "output_files": out_info,
                    "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
                })
                success = True
                break
            else:
                lines = stdout_text.strip().split("\n")
                real_errors = [l for l in lines if any(k in l.lower() for k in (
                    "not found", "invalid", "error", "cannot", "aborting", "unknown",
                    "no such", "failed", "parsing"
                ))]
                error_lines = [l for l in lines if not l.startswith("[libx264") and not l.startswith("[aac")]
                last_error = "\n".join(real_errors[-10:])[-2000:] if real_errors else "\n".join(error_lines[-5:])[-2000:]
                print(f"    ⚠ 执行失败 (尝试 {attempt+1}/{max_retries}) — exit={result.returncode}")
                _append_command_log(project, {
                    "type": "execution_failure",
                    "content": content_name,
                    "plan_index": i,
                    "attempt": attempt + 1,
                    "command": command,
                    "exit_code": result.returncode,
                    "elapsed_sec": round(elapsed, 1),
                    "last_error": last_error[:500],
                    "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
                })
                if attempt < max_retries - 1:
                    command = _fix_with_deepseek(fixer_prompt, content_name, command, last_error,
                                                  project, config, f"execute_retry_{i+1}_attempt_{attempt+1}")

        if not success:
            outputs.append({
                "content": content_name,
                "command": command,
                "error": last_error,
                "status": "failed",
            })
            print(f"    ✗ {content_name}: 执行失败（已重试 {max_retries} 次）")

    # 保留 /tmp 中间文件（供排查）

    project["outputs"] = outputs
    project["current_phase"] = "done"
    save_project(project)
    print(f"\n  ✓ 执行完成: {len(outputs)} 个方案 → {output_dir}/")
    return project


def _fix_with_deepseek(fixer_template: str, content_name: str, command: str,
                        error: str, project: dict, config: dict, log_label: str) -> str:
    """将错误发送到修复角色 DeepSeek 修正命令"""
    fix_message = fixer_template.replace("{command}", command).replace("{error}", error)
    save_prompt(project, log_label, fix_message)
    retry_response = ds_send(fix_message, "fixer", project, config)
    save_response(project, log_label, {"response": retry_response})
    from utils.command_extractor import extract_clean_command
    fixed = extract_clean_command(retry_response).strip()
    if fixed:
        return fixed
    # 修复师返回空命令时保留原命令，避免空命令被当作“执行成功”
    print(f"    ⚠ 修复师返回空命令，保留原命令")
    return command


def _extract_command(response: str) -> str:
    """从 AI 响应中提取可执行命令"""
    text = response.strip()

    # 查找 JSON 代码块（可能在文字说明后面）
    import re
    # 优先找 bash/sh 代码块，再找任何代码块
    json_match = re.search(r'```(?:bash|sh)\s*\n?([\s\S]*?)\n?```', text)
    if not json_match:
        json_match = re.search(r'```(?:\w*)\s*\n?([\s\S]*?)\n?```', text)
    if json_match:
        text = json_match.group(1).strip()

    # 尝试解析 JSON
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            if "plan" in data:
                return data["plan"]
            if "plans" in data and isinstance(data["plans"], list) and len(data["plans"]) > 0:
                # 合并所有方案的命令，用 && 连接
                commands = []
                for p in data["plans"]:
                    cmd = p.get("plan", "").strip()
                    if cmd:
                        commands.append(cmd)
                if commands:
                    return " && ".join(commands)
    except json.JSONDecodeError:
        pass

    return text
