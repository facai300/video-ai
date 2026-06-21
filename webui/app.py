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

# 确保项目根在 path 中
sys.path.insert(0, str(Path(__file__).parent.parent))

from main import load_config, PHASE_ORDER, import_phase
from utils.project import create_project, load_project, save_project
from utils.gemini_api import chat_raw
from utils.ffmpeg import is_m3u8_url, download_m3u8

# 切换到项目根目录，确保所有相对路径（config.yaml, prompts/ 等）正确
BASE_DIR = Path(__file__).resolve().parent.parent
os.chdir(str(BASE_DIR))

# m3u8 下载缓存目录
M3U8_CACHE = BASE_DIR / "projects" / "_m3u8_cache"

app = Flask(__name__)
app.config["SECRET_KEY"] = "video-ai-webui"

# 所有 API 错误统一返回 JSON，不返回 HTML
@app.errorhandler(404)
def not_found(e):
    return jsonify({"error": "接口不存在"}), 404

@app.errorhandler(500)
def server_error(e):
    return jsonify({"error": "服务器内部错误"}), 500

# ---- 全局状态 ----
_LOG_DONE = object()  # 哨兵：标记日志流结束

pipeline_status = {
    "running": False,
    "stopped": False,
    "phase": None,
    "video_dir": None,
    "log_queue": None,
    "thread": None,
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


# ============ 输入解析 ============

def _resolve_video_input(raw: str, log_func: callable = print) -> str:
    """将用户输入（本地目录或 m3u8 URL）解析为本地视频目录，通过 log_func 输出进度"""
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

        # 用 hash 做项目名：projects/m3u8_hash/ 下直接放 input.mp4
        # create_project 会把它复制到 projects/m3u8_hash/original/ 下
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
    start_phase = data.get("phase", "slicing")

    if pipeline_status["running"]:
        return jsonify({"error": "已有任务在运行"}), 400

    config = load_config()
    log_queue = queue.Queue()
    pipeline_status["running"] = True
    pipeline_status["stopped"] = False
    pipeline_status["phase"] = "resolve"
    pipeline_status["video_dir"] = raw_input
    pipeline_status["log_queue"] = log_queue

    thread = threading.Thread(
        target=_run_pipeline_bg,
        args=(raw_input, start_phase, config, log_queue),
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


def _run_pipeline_bg(raw_input: str, start_phase: str, config: dict, log_queue: queue.Queue):
    """后台运行 pipeline，日志推入队列"""
    def log(msg: str):
        log_queue.put(msg)
        print(msg)

    try:
        # 第一步：解析输入（m3u8 URL 需要先下载）
        log("  [输入] 解析视频来源...")
        video_dir = _resolve_video_input(raw_input, log_func=log)
        log(f"  [输入] 视频目录: {video_dir}")

        if not video_dir or not Path(video_dir).is_dir():
            log(f"❌ 无效的视频目录: {video_dir}")
            return

        proj_name = Path(video_dir).name
        proj_json = PROJECTS_DIR / proj_name / "project.json"
        if proj_json.exists():
            log(f"📂 加载已有项目: {proj_name}")
            project = load_project(proj_name)
        else:
            log(f"🆕 创建新项目: {proj_name}")
            project = create_project(video_dir)

        start_idx = PHASE_ORDER.index(start_phase)
        for phase in PHASE_ORDER[start_idx:]:
            if pipeline_status["stopped"]:
                log("⏹ 用户停止")
                break

            current = project.get("current_phase", "slicing")
            if phase != current and PHASE_ORDER.index(phase) < PHASE_ORDER.index(current):
                log(f"  [跳过] {phase} 已完成")
                continue

            log(f"\n{'=' * 40}")
            log(f"  阶段: {phase}")
            log(f"{'=' * 40}")
            pipeline_status["phase"] = phase

            module = import_phase(phase)
            project = module.run(project, config)

            if phase == "plan" and project.get("current_phase") == "plan":
                continue
            if phase == "execute" and project.get("current_phase") == "plan":
                continue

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
        # 放入哨兵通知 SSE 结束（不设 None，避免竞态）
        try:
            log_queue.put(_LOG_DONE)
        except Exception:
            pass


# ============ Prompt Lab API ============

@app.route("/api/prompts")
def api_prompts_list():
    """列出所有 prompt 文件"""
    files = _walk_prompt_files()
    return jsonify(files)


def _walk_prompt_files() -> list:
    """递归扫描 prompts/ 目录"""
    result = []
    base = PROMPTS_DIR
    for f in sorted(base.rglob("*.txt")):
        rel = str(f.relative_to(base))
        label = rel.replace(".txt", "").replace("/", " / ")
        result.append({
            "path": rel,
            "label": label,
            "full_path": str(f),
        })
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
    session_id = data.get("session_id", "planner")
    files = data.get("files", [])

    if not prompt_text:
        return jsonify({"error": "prompt 内容为空"}), 400

    # 校验文件路径
    valid_files = []
    for f in files:
        p = Path(f)
        if p.exists():
            valid_files.append(str(p.resolve()))
        else:
            return jsonify({"error": f"文件不存在: {f}"}), 400

    try:
        response = chat_raw(prompt_text, session_id=session_id, files=valid_files or None)
        return jsonify({"response": response})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/prompts/approve", methods=["POST"])
def api_prompt_approve():
    """批准固化 prompt — 创建 .approved 标记文件"""
    data = request.get_json()
    file_path = data.get("path", "")
    safe = _safe_prompt_path(file_path)
    if not safe:
        return jsonify({"error": "无效路径"}), 400
    marker = safe.with_suffix(".approved")
    marker.write_text(f"approved at {time.strftime('%Y-%m-%d %H:%M:%S')}", encoding="utf-8")
    return jsonify({"status": "approved", "path": file_path})


def _safe_prompt_path(relative: str) -> Path | None:
    """校验 prompt 路径，防止目录穿越"""
    full = (PROMPTS_DIR / relative).resolve()
    if not str(full).startswith(str(PROMPTS_DIR.resolve())):
        return None
    if not full.exists():
        return None
    return full


# ============ Projects API ============

@app.route("/api/projects/check")
def api_project_check():
    """通过视频目录路径检查项目状态"""
    video_dir = request.args.get("dir", "")
    proj_name = Path(video_dir).name
    proj_json = PROJECTS_DIR / proj_name / "project.json"
    if proj_json.exists():
        try:
            proj = load_project(proj_name)
            return jsonify({
                "exists": True,
                "name": proj_name,
                "phase": proj.get("current_phase", "unknown"),
                "segments": len(proj.get("segments", [])),
                "outputs": len(proj.get("outputs", [])),
                "review_count": proj.get("review_count", 0),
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
                segments_count = len(proj.get("segments", []))
                outputs_count = len(proj.get("outputs", []))
                phase = proj.get("current_phase", "unknown")
                projects.append({
                    "name": d.name,
                    "phase": phase,
                    "segments": segments_count,
                    "outputs": outputs_count,
                })
            except Exception:
                projects.append({"name": d.name, "phase": "error"})
    return jsonify(projects)


@app.route("/api/projects/<name>")
def api_project_detail(name):
    """返回项目文件树和元数据"""
    proj_dir = PROJECTS_DIR / name
    if not proj_dir.is_dir():
        return jsonify({"error": "项目不存在"}), 404

    try:
        project = load_project(name)
    except Exception as e:
        project = {}

    tree = _build_file_tree(proj_dir)
    return jsonify({
        "name": name,
        "project": project,
        "tree": tree,
    })


@app.route("/api/projects/<name>/file")
def api_project_file(name):
    """读取项目内文件"""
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


def _safe_project_path(project_name: str, relative: str) -> Path | None:
    """校验项目文件路径"""
    proj_dir = (PROJECTS_DIR / project_name).resolve()
    relative = relative.lstrip("/")  # 防止前导 / 导致路径逃逸
    full = (proj_dir / relative).resolve()
    if not str(full).startswith(str(proj_dir)):
        return None
    if not full.exists():
        return None
    return full


def _build_file_tree(dir_path: Path, prefix: str = "") -> list:
    """递归构建文件树"""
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


# ============ Config API ============

@app.route("/api/config")
def api_config():
    config = load_config()
    return jsonify(config)


# ============ 启动 ============

def main():
    # 检查是否正确在项目根目录运行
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
