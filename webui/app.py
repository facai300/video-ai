"""Web UI — Flask 应用"""

import json
import os
import sys
import threading
import queue
import time
from pathlib import Path

import yaml
from flask import Flask, jsonify, render_template, request, Response, send_from_directory

sys.path.insert(0, str(Path(__file__).parent.parent))

from main import load_config, PHASE_ORDER, import_phase
from utils.project import create_project, load_project, save_project
from utils.gemini_api import chat_raw
from utils.ffmpeg import is_m3u8_url, download_m3u8

BASE_DIR = Path(__file__).resolve().parent.parent
os.chdir(str(BASE_DIR))

M3U8_CACHE = BASE_DIR / "projects" / "_m3u8_cache"

app = Flask(__name__)
app.config["SECRET_KEY"] = "video-ai-webui"

@app.errorhandler(404)
def not_found(e):
    return jsonify({"error": "接口不存在"}), 404

@app.errorhandler(500)
def server_error(e):
    return jsonify({"error": "服务器内部错误"}), 500

_LOG_DONE = object()

pipeline_status = {
    "running": False,
    "stopped": False,
    "phase": None,
    "video_dir": None,
    "log_queue": None,
    "thread": None,
    "session_mode": "new",
}

PROJECTS_DIR = BASE_DIR / "projects"
PROMPTS_DIR = BASE_DIR / "prompts"


# ============ 页面路由 ============

@app.route("/")
def index():
    return render_template("pipeline.html", phases=PHASE_ORDER)

@app.route("/prompt-lab")
def prompt_lab():
    return render_template("prompt_lab.html")

@app.route("/projects")
def projects_page():
    return render_template("projects.html")

@app.route("/outputs")
def outputs_page():
    return render_template("outputs.html")

@app.route("/command-logs")
def command_logs_page():
    return render_template("command_logs.html")

@app.route("/api-history")
def api_history_page():
    return render_template("api_history.html")


# ============ 输入解析 ============

def _resolve_video_input(raw: str, log_func: callable = print) -> str:
    if is_m3u8_url(raw):
        import hashlib
        url_hash = hashlib.md5(raw.encode()).hexdigest()[:12]
        cache_dir = M3U8_CACHE / url_hash
        mp4_path = cache_dir / "input.mp4"
        if not mp4_path.exists():
            log_func(f"  [m3u8] 检测到流地址，开始下载...")
            download_m3u8(raw, str(cache_dir), progress_cb=log_func)
            log_func(f"  ✓ 下载完成")
        else:
            log_func(f"  [m3u8] 使用缓存: {mp4_path}")
        proj_dir = Path("projects") / f"m3u8_{url_hash}"
        proj_dir.mkdir(parents=True, exist_ok=True)
        target = proj_dir / "input.mp4"
        if not target.exists():
            import shutil
            shutil.copy2(str(mp4_path), str(target))
        return str(proj_dir)
    return raw.strip()


# ============ Pipeline API ============

@app.route("/api/pipeline/start", methods=["POST"])
def api_pullen_start():
    data = request.get_json()
    raw_input = data.get("video_dir", "")
    start_phase = data.get("phase", "compress")
    session_mode = data.get("session_mode", "new")
    if pipeline_status["running"]:
        return jsonify({"error": "已有任务在运行"}), 400
    config = load_config()
    log_queue = queue.Queue()
    pipeline_status["running"] = True
    pipeline_status["stopped"] = False
    pipeline_status["phase"] = "resolve"
    pipeline_status["video_dir"] = raw_input
    pipeline_status["session_mode"] = session_mode
    pipeline_status["log_queue"] = log_queue
    thread = threading.Thread(
        target=_run_pipeline_bg,
        args=(raw_input, start_phase, config, log_queue, session_mode),
        daemon=True,
    )
    pipeline_status["thread"] = thread
    thread.start()
    return jsonify({"status": "started"})

@app.route("/api/pipeline/stop", methods=["POST"])
def api_pipeline_stop():
    pipeline_status["stopped"] = True
    pipeline_status["running"] = False
    return jsonify({"status": "stopped"})

@app.route("/api/pipeline/status")
def api_pipeline_status():
    return jsonify({
        "running": pipeline_status["running"],
        "phase": pipeline_status["phase"],
        "video_dir": pipeline_status["video_dir"],
    })

@app.route("/api/pipeline/logs")
def api_pipeline_logs():
    def generate():
        q = pipeline_status["log_queue"]
        while True:
            if q is None:
                yield "data: {}\n\n"
                break
            try:
                msg = q.get(timeout=1)
                if msg is _LOG_DONE:
                    break
                yield f"data: {json.dumps({'msg': msg})}\n\n"
            except queue.Empty:
                yield f"data: {json.dumps({'heartbeat': True})}\n\n"
    return Response(generate(), mimetype="text/event-stream")




def _reset_phases_from(project: dict, start_phase: str):
    """选择重做阶段：删除该阶段及之后阶段的文件，重置状态"""
    import shutil
    proj_dir = Path(project["video_dir"])

    # 各阶段产生的文件/目录
    phase_outputs = {
        "compress": ["compressed"],
        "slice": ["segments"],
        "describe": ["descriptions"],
        "plan": ["descriptions/clip_scheme.txt", "descriptions/clip_scheme_redo_*.txt"],
        "narrate": ["descriptions/narration.txt"],
        "validate": [],
        "execute": ["output"],
    }
    # 各阶段对应的 project.json 状态键
    phase_state_keys = {
        "compress": ["current_phase"],
        "slice": ["segments", "segment_times", "compressed"],
        "describe": ["descriptions", "descriptions_file"],
        "plan": ["plans", "clip_scheme_file", "clip_scheme_round"],
        "narrate": ["narration_file", "narration_audio"],
        "validate": ["validated", "validate_count"],
        "execute": ["outputs"],
    }

    # 找到 start_phase 及之后的所有阶段
    start_idx = PHASE_ORDER.index(start_phase)
    affected = PHASE_ORDER[start_idx:]

    # 删除文件
    for phase in affected:
        for pattern in phase_outputs.get(phase, []):
            for p in proj_dir.glob(pattern):
                if p.exists():
                    if p.is_dir():
                        shutil.rmtree(p)
                    else:
                        p.unlink()

    # 重置 project.json 状态
    for phase in affected:
        for key in phase_state_keys.get(phase, []):
            project.pop(key, None)

    # 清理临时文件
    if proj_dir.exists():
        pending = proj_dir / "pending"
        if pending.exists():
            shutil.rmtree(pending)

    project["current_phase"] = start_phase

def _run_pipeline_bg(raw_input: str, start_phase: str, config: dict, log_queue: queue.Queue,
                   session_mode: str = "new"):
    def log(msg: str):
        log_queue.put(msg)
        print(msg)
    try:
        log("  [输入] 解析视频来源...")
        video_dir = _resolve_video_input(raw_input, log_func=log)
        log(f"  [输入] 视频目录: {video_dir}")
        if not video_dir or not Path(video_dir).is_dir():
            log(f"❌ 无效的视频目录: {video_dir}")
            return
        proj_name = Path(video_dir).name
        proj_json = Path(video_dir) / "project.json"
        if proj_json.exists():
            log(f"📂 加载已有项目: {proj_name}")
            project = load_project(video_dir)
        else:
            log(f"🆕 创建新项目: {proj_name}")
            project = create_project(video_dir)
        project["session_mode"] = session_mode
        # 新会话模式：清空所有角色的会话
        if session_mode != "reuse":
            project["conversations"] = {}
            log(f"  [会话] 新会话模式：所有角色会话已重置")
        else:
            log(f"  [会话] 复用模式：各角色使用已有会话")
        # 选择从某阶段重做时，清理该阶段及之后阶段的文件
        if start_phase != "compress":
            _reset_phases_from(project, start_phase)
            log(f"  [重做] 已清理 {start_phase} 及之后阶段的文件")
        save_project(project)
        start_idx = PHASE_ORDER.index(start_phase)
        idx = start_idx
        while idx < len(PHASE_ORDER):
            phase = PHASE_ORDER[idx]
            if pipeline_status["stopped"]:
                log("⏹ 用户停止")
                break
            current = project.get("current_phase", "compress")
            if phase != current and PHASE_ORDER.index(phase) < PHASE_ORDER.index(current):
                log(f"  [跳过] {phase} 已完成")
                idx += 1
                continue
            log(f"\n{'=' * 40}")
            log(f"  阶段: {phase}")
            log(f"{'=' * 40}")
            pipeline_status["phase"] = phase
            module = import_phase(phase)
            project = module.run(project, config)
            if phase == "validate" and project.get("current_phase") == "validate":
                log(f"\n  ↻ 验证迭代")
                continue
            idx += 1
        status = project.get("current_phase", "unknown")
        if status == "done":
            log("\n✅ 流水线全部完成！")
        else:
            log(f"\n流水线状态: {status}")
    except Exception as e:
        log(f"\n❌ 运行失败: {e}")
        import traceback
        log(traceback.format_exc())
    finally:
        pipeline_status["running"] = False
        try:
            log_queue.put(_LOG_DONE)
        except Exception:
            pass



def _resolve_m3u8_dir(raw: str) -> str:
    """将 m3u8 URL 解析为项目目录"""
    if is_m3u8_url(raw):
        import hashlib
        url_hash = hashlib.md5(raw.encode()).hexdigest()[:12]
        return str(PROJECTS_DIR / f"m3u8_{url_hash}")
    return raw.strip()


# ============ 待审核命令 API（基于文件） ============

@app.route("/api/pipeline/pending-command")
def api_pending_command():
    from utils.pipeline_state import get_pending_command
    video_dir = _resolve_m3u8_dir(request.args.get("dir", ""))
    if not video_dir:
        return jsonify({"pending": False})
    pending = get_pending_command(video_dir)
    if not pending:
        return jsonify({"pending": False})
    return jsonify({"pending": True, "command": pending["command"], "content_name": pending["content_name"]})


@app.route("/api/pipeline/approve-command", methods=["POST"])
def api_approve_command():
    from utils.pipeline_state import approve_command
    data = request.get_json()
    video_dir = _resolve_m3u8_dir(data.get("dir", ""))
    approved = data.get("command", "")
    if not video_dir or not approved:
        return jsonify({"error": "参数不完整"}), 400
    approve_command(video_dir, approved)
    return jsonify({"status": "approved"})

@app.route("/api/pipeline/reject-command", methods=["POST"])
def api_reject_command():
    from utils.pipeline_state import reject_command
    data = request.get_json()
    video_dir = _resolve_m3u8_dir(data.get("dir", ""))
    if not video_dir:
        return jsonify({"error": "缺少项目路径"}), 400
    reject_command(video_dir)
    return jsonify({"status": "rejected"})


# ============ Prompt Lab API ============

@app.route("/api/prompts")
def api_prompts_list():
    files = _walk_prompt_files()
    return jsonify(files)

def _walk_prompt_files() -> list:
    result = []
    base = PROMPTS_DIR
    for f in sorted(base.rglob("*.txt")):
        rel = str(f.relative_to(base))
        label = rel.replace(".txt", "").replace("/", " / ")
        result.append({"path": rel, "label": label, "full_path": str(f)})
    return result

@app.route("/api/prompts/content", methods=["GET"])
def api_prompt_content():
    file_path = request.args.get("path", "")
    safe = _safe_prompt_path(file_path)
    if not safe:
        return jsonify({"error": "无效路径"}), 400
    content = safe.read_text(encoding="utf-8")
    return jsonify({"path": file_path, "content": content})

@app.route("/api/prompts/content", methods=["PUT"])
def api_prompt_update():
    data = request.get_json()
    file_path = data.get("path", "")
    content = data.get("content", "")
    safe = _safe_prompt_path(file_path)
    if not safe:
        return jsonify({"error": "无效路径"}), 400
    safe.write_text(content, encoding="utf-8")
    return jsonify({"status": "saved"})

@app.route("/api/prompts/test", methods=["POST"])
def api_prompt_test():
    data = request.get_json()
    prompt_text = data.get("prompt", "")
    files = data.get("files", [])
    system_prompt = data.get("system_prompt", "")
    model = data.get("model", "gemini-3-flash")
    if not prompt_text:
        return jsonify({"error": "prompt 内容为空"}), 400
    valid_files = []
    for f in files:
        p = Path(f)
        if p.exists():
            valid_files.append(str(p.resolve()))
        else:
            return jsonify({"error": f"文件不存在: {f}"}), 400
    try:
        is_deepseek = model.startswith("deepseek/")
        conversation_id = data.get("conversation_id")
        if is_deepseek:
            from utils.deepseek_api import chat as ds_chat
            result = ds_chat(prompt_text, conversation_id=conversation_id,
                             system_prompt=system_prompt or None, model=model)
        else:
            from utils.gemini_api import chat as gemini_chat
            result = gemini_chat(prompt_text, conversation_id=conversation_id,
                                 files=valid_files or None,
                                 system_prompt=system_prompt or None, model=model)
        return jsonify({"response": result.get("text", ""), "conversation_id": result.get("conversation_id")})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/api/prompts/approve", methods=["POST"])
def api_prompt_approve():
    data = request.get_json()
    file_path = data.get("path", "")
    safe = _safe_prompt_path(file_path)
    if not safe:
        return jsonify({"error": "无效路径"}), 400
    marker = safe.with_suffix(".approved")
    marker.write_text(f"approved at {time.strftime('%Y-%m-%d %H:%M:%S')}", encoding="utf-8")
    return jsonify({"status": "approved", "path": file_path})

def _safe_prompt_path(relative: str) -> Path | None:
    full = (PROMPTS_DIR / relative).resolve()
    if not str(full).startswith(str(PROMPTS_DIR.resolve())):
        return None
    if not full.exists():
        return None
    return full


# ============ Projects API ============

@app.route("/api/projects/check")
def api_project_check():
    video_dir = request.args.get("dir", "")
    if is_m3u8_url(video_dir):
        import hashlib
        url_hash = hashlib.md5(video_dir.encode()).hexdigest()[:12]
        proj_path = PROJECTS_DIR / f"m3u8_{url_hash}"
    else:
        proj_path = Path(video_dir)
    proj_json = proj_path / "project.json"
    if proj_json.exists():
        try:
            proj = load_project(str(proj_path))
            return jsonify({
                "exists": True, "name": proj_path.name,
                "phase": proj.get("current_phase", "unknown"),
                "segments": len(proj.get("segments", [])),
                "outputs": len(proj.get("outputs", [])),
            })
        except Exception as e:
            return jsonify({"exists": False, "error": str(e)})
    return jsonify({"exists": False})

@app.route("/api/projects")
def api_projects_list():
    projects = []
    if not PROJECTS_DIR.exists():
        return jsonify([])
    for d in sorted(PROJECTS_DIR.iterdir()):
        if d.is_dir() and (d / "project.json").exists():
            try:
                proj = load_project(d.name)
                projects.append({
                    "name": d.name, "phase": proj.get("current_phase", "unknown"),
                    "segments": len(proj.get("segments", [])),
                    "outputs": len(proj.get("outputs", [])),
                })
            except Exception:
                projects.append({"name": d.name, "phase": "error"})
    return jsonify(projects)

@app.route("/api/projects/<name>")
def api_project_detail(name):
    proj_dir = PROJECTS_DIR / name
    if not proj_dir.is_dir():
        return jsonify({"error": "项目不存在"}), 404
    try:
        project = load_project(name)
    except Exception:
        project = {}
    tree = _build_file_tree(proj_dir)
    return jsonify({"name": name, "project": project, "tree": tree})

@app.route("/api/projects/<name>/file")
def api_project_file(name):
    file_rel = request.args.get("path", "")
    safe = _safe_project_path(name, file_rel)
    if not safe:
        return jsonify({"error": "无效路径"}), 400
    try:
        content = safe.read_text(encoding="utf-8")
        return jsonify({"content": content})
    except UnicodeDecodeError:
        return jsonify({"content": "[二进制文件]"})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

# ============ API 历史 ============

@app.route("/api/projects/<name>/calls")
def api_project_calls(name):
    raw_dir = request.args.get("dir", "")
    if raw_dir:
        proj_dir = Path(raw_dir)
    else:
        proj_dir = Path("projects") / name
        if not proj_dir.is_dir():
            proj_dir = Path(name)
    prompts_dir = proj_dir / "prompts"
    if not prompts_dir.is_dir():
        return jsonify([])
    calls = {}
    for f in sorted(prompts_dir.iterdir()):
        key = f.name.replace("_request.txt", "").replace("_response.json", "")
        entry = calls.setdefault(key, {"label": key})
        if f.name.endswith("_request.txt"):
            entry["request_file"] = str(f)
        elif f.name.endswith("_response.json"):
            entry["response_file"] = str(f)
    return jsonify([v for k, v in sorted(calls.items())])

@app.route("/api/projects/<name>/call-file")
def api_project_call_file(name):
    file_path = request.args.get("path", "")
    p = Path(file_path)
    if not p.exists():
        return jsonify({"error": "文件不存在"}), 404
    try:
        content = p.read_text(encoding="utf-8")
        return jsonify({"content": content})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

def _safe_project_path(project_name: str, relative: str) -> Path | None:
    proj_dir = (PROJECTS_DIR / project_name).resolve()
    relative = relative.lstrip("/")
    full = (proj_dir / relative).resolve()
    if not str(full).startswith(str(proj_dir)):
        return None
    if not full.exists():
        return None
    return full

def _build_file_tree(dir_path: Path, prefix: str = "") -> list:
    items = []
    for f in sorted(dir_path.iterdir()):
        if f.name.startswith("."):
            continue
        rel = f.relative_to(dir_path)
        if f.is_dir():
            children = _build_file_tree(f, prefix)
            items.append({"name": f.name, "type": "dir", "children": children})
        else:
            size = f.stat().st_size
            items.append({"name": f.name, "type": "file", "path": str(rel), "size": size})
    return items


# ============ Output Viewer API ============

@app.route("/api/outputs")
def api_outputs_list():
    outputs = []
    if PROJECTS_DIR.exists():
        for d in sorted(PROJECTS_DIR.iterdir()):
            if d.is_dir():
                output_dir = d / "output"
                if output_dir.exists():
                    videos = []
                    for v in sorted(output_dir.glob("*.mp4")):
                        rel = f"projects/{d.name}/output/{v.name}"
                        size_mb = v.stat().st_size / 1024 / 1024
                        videos.append({"name": v.name, "path": rel, "url": f"/api/serve-file?path={rel}", "size_mb": round(size_mb, 1)})
                    if videos:
                        outputs.append({"project": d.name, "type": "projects", "dir": str(d), "videos": videos})
    for candidate in sorted(Path(".").iterdir()):
        if candidate.is_dir() and not candidate.name.startswith("."):
            proj_json = candidate / "project.json"
            output_dir = candidate / "output"
            if proj_json.exists() and output_dir.exists():
                videos = []
                for v in sorted(output_dir.glob("*.mp4")):
                    size_mb = v.stat().st_size / 1024 / 1024
                    rel = f"{candidate.name}/output/{v.name}"
                    videos.append({"name": v.name, "path": str(v), "url": f"/api/serve-file?path={rel}", "size_mb": round(size_mb, 1)})
                if videos:
                    outputs.append({"project": candidate.name, "type": "in-source", "dir": str(candidate), "videos": videos})
    return jsonify(outputs)

@app.route("/api/serve-file")
def api_serve_file():
    file_path = request.args.get("path", "")
    candidates = [Path("projects") / file_path, Path(file_path), Path(file_path.replace("projects/", "", 1))]
    for c in candidates:
        c = c.resolve()
        if c.exists() and c.is_file():
            ext = c.suffix.lower()
            if ext in (".mp4", ".jpg", ".png", ".gif", ".webm", ".mov"):
                return send_from_directory(str(c.parent), c.name)
    return jsonify({"error": "文件不存在"}), 404


# ============ Command Log API ============

@app.route("/api/command-logs")
def api_command_logs():
    logs = []
    if PROJECTS_DIR.exists():
        for d in sorted(PROJECTS_DIR.iterdir()):
            if d.is_dir():
                log_file = d / "commands_log.json"
                if log_file.exists():
                    try:
                        entries = json.loads(log_file.read_text(encoding="utf-8"))
                        if entries:
                            logs.append({"project": d.name, "type": "projects", "entries": entries})
                    except Exception:
                        pass
    for candidate in sorted(Path(".").iterdir()):
        if candidate.is_dir() and not candidate.name.startswith("."):
            log_file = candidate / "commands_log.json"
            if log_file.exists():
                try:
                    entries = json.loads(log_file.read_text(encoding="utf-8"))
                    if entries:
                        logs.append({"project": candidate.name, "type": "in-source", "dir": str(candidate), "entries": entries})
                except Exception:
                    pass
    return jsonify(logs)


# ============ Config API ============

@app.route("/api/config")
def api_config():
    config = load_config()
    return jsonify(config)


# ============ 中间文件清理 ============

@app.route("/api/pipeline/cleanup", methods=["POST"])
def api_pipeline_cleanup():
    """一键删除中间文件（保留原视频和输出）"""
    data = request.get_json()
    video_dir = _resolve_m3u8_dir(data.get("dir", ""))
    if not video_dir:
        return jsonify({"error": "缺少项目路径"}), 400

    proj_dir = Path(video_dir)
    deleted = []
    kept = []

    # 删除的中间目录/文件
    targets = ["compressed", "segments", "descriptions", "discussions", "prompts", "pending", "commands_log.json"]
    for t in targets:
        p = proj_dir / t
        if p.exists():
            import shutil
            if p.is_dir():
                shutil.rmtree(p)
            else:
                p.unlink()
            deleted.append(t)

    # 保留：原视频、output、project.json、project状态
    if not (proj_dir / "output").exists():
        (proj_dir / "output").mkdir(exist_ok=True)

    # 重置 project.json 中间状态
    from utils.project import load_project, save_project
    try:
        project = load_project(video_dir)
        # 保留原视频和基本信息，清空处理状态
        for key in ["compressed", "segments", "segment_times", "descriptions",
                    "discussions", "plans", "outputs", "narration_file",
                    "narration_audio", "clip_scheme_file", "validated",
                    "validate_count", "descriptions_file", "creative_brief",
                    "clip_scheme_round", "review_count", "conversations"]:
            project.pop(key, None)
        project["current_phase"] = "compress"
        save_project(project)
    except Exception as e:
        return jsonify({"error": f"重置项目失败: {e}"}), 500

    return jsonify({
        "status": "cleaned",
        "deleted": deleted,
        "video_dir": video_dir,
    })


# ============ 启动 ============

def main():
    if not (BASE_DIR / "config.yaml").exists():
        print(f"错误: 请在项目根目录运行")
        print(f"       cd {BASE_DIR} && python -m webui.app")
        return
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", 5000))
    print(f"  Web UI: http://{host}:{port}")
    app.run(host=host, port=port, debug=True, use_reloader=False, threaded=True)


if __name__ == "__main__":
    main()
