// Video AI Pipeline Web UI — 前端逻辑

// ============ 安全 fetch 工具 ============

/** 安全的 JSON fetch，非 JSON 响应自动转成友好错误，避免 "Unexpected token" */
async function safeFetchJSON(url, options = {}) {
    const resp = await fetch(url, options);
    const text = await resp.text();
    try {
        return JSON.parse(text);
    } catch (e) {
        // 非 JSON 响应（如 Flask debug 错误页）
        const snippet = text.replace(/<[^>]+>/g, "").substring(0, 200).trim();
        throw new Error(`服务器返回了非 JSON 数据 (${resp.status}): ${snippet}`);
    }
}

// ============ Pipeline 页 ============

let eventSource = null;

function onDirChange() {
    checkProjectStatus();
}

function checkProjectStatus() {
    const videoDir = document.getElementById("video_dir").value.trim();
    if (!videoDir) return;

    const hint = document.getElementById("resume-hint");
    const phaseSelect = document.getElementById("start-phase");

    fetch(`/api/projects/check?dir=${encodeURIComponent(videoDir)}`)
        .then(r => { if (!r.ok) throw new Error(`HTTP ${r.status}`); return r.json(); })
        .then(data => {
            if (data.exists) {
                const phase = data.phase;
                hint.style.display = "block";
                hint.textContent = `📌 已有进度: ${phase} 阶段 (${data.segments} 片段)`;
                // 选中对应阶段
                if (phaseSelect.querySelector(`option[value="${phase}"]`)) {
                    phaseSelect.value = phase;
                }
                // 更新指示灯
                updatePhaseDotsForPhase(phase);
            } else {
                hint.style.display = "none";
                phaseSelect.value = "compress";
                resetPhaseDots();
            }
        })
        .catch(() => {});
}

function updatePhaseDotsForPhase(currentPhase) {
    const order = ["slicing", "describe", "discuss", "plan", "execute", "review"];
    document.querySelectorAll(".phase-item").forEach(el => {
        const p = el.dataset.phase;
        const dot = el.querySelector(".phase-dot");
        const idx = order.indexOf(p);
        const curIdx = order.indexOf(currentPhase);
        if (idx < curIdx) dot.className = "phase-dot done";
        else if (idx === curIdx) dot.className = "phase-dot pending";
        else dot.className = "phase-dot pending";
    });
}

function resetPhaseDots() {
    document.querySelectorAll(".phase-item .phase-dot").forEach(d => {
        d.className = "phase-dot pending";
    });
}

function startPipeline() {
    const videoDir = document.getElementById("video_dir").value.trim();
    if (!videoDir) {
        alert("请输入视频目录路径");
        return;
    }

    const startPhase = document.getElementById("start-phase").value;
    const sessionMode = document.getElementById("session-mode").value;

    safeFetchJSON("/api/pipeline/start", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({video_dir: videoDir, phase: startPhase, session_mode: sessionMode}),
    })
    .then(data => {
        if (data.error) { alert(data.error); return; }
        document.getElementById("btn-start").disabled = true;
        document.getElementById("btn-stop").disabled = false;
        document.getElementById("status-text").textContent = "运行中...";
        document.getElementById("log-area").innerHTML = "";
        connectSSE();
        startCommandPolling();
    })
    .catch(e => alert("启动失败: " + e));
}

function stopPipeline() {
    safeFetchJSON("/api/pipeline/stop", {method: "POST"})
        .then(() => {
            document.getElementById("btn-start").disabled = false;
            document.getElementById("btn-stop").disabled = true;
            document.getElementById("status-text").textContent = "已停止";
            stopCommandPolling();
        });
}

function connectSSE() {
    if (eventSource) eventSource.close();
    eventSource = new EventSource("/api/pipeline/logs");

    eventSource.onmessage = function(e) {
        try {
            const data = JSON.parse(e.data);
            if (data.heartbeat) return;

            const logArea = document.getElementById("log-area");
            // 移除 placeholder
            const placeholder = logArea.querySelector(".log-placeholder");
            if (placeholder) placeholder.remove();

            const line = document.createElement("div");
            line.textContent = data.msg || data;
            logArea.appendChild(line);
            logArea.scrollTop = logArea.scrollHeight;

            // 更新阶段指示灯
            updatePhaseDots(data.msg);
        } catch(err) {
            // ignore
        }
    };

    eventSource.onerror = function() {
        stopCommandPolling();
        eventSource.close();
        eventSource = null;
        document.getElementById("btn-start").disabled = false;
        document.getElementById("btn-stop").disabled = true;

        fetch("/api/pipeline/status")
            .then(r => { if (!r.ok) throw new Error(`HTTP ${r.status}`); return r.json(); })
            .then(s => {
                if (!s.running) {
                    document.getElementById("status-text").textContent = "运行完毕";
                }
            });
    };
}

function updatePhaseDots(msg) {
    if (!msg) return;
    // 检测阶段标记如 "阶段: slicing"
    const match = msg.match(/阶段:\s*(\w+)/);
    if (match) {
        const phase = match[1];
        document.querySelectorAll(".phase-item").forEach(el => {
            const p = el.dataset.phase;
            const dot = el.querySelector(".phase-dot");
            if (p === phase) {
                dot.className = "phase-dot running";
            } else if (PHASE_ORDER.indexOf(p) < PHASE_ORDER.indexOf(phase)) {
                dot.className = "phase-dot done";
            }
        });
    }
    if (msg.includes("全部完成")) {
        document.querySelectorAll(".phase-item").forEach(el => {
            el.querySelector(".phase-dot").className = "phase-dot done";
        });
    }
}

const PHASE_ORDER = ["compress", "slice", "describe", "plan", "narrate", "validate", "execute"];

function clearLog() {
    const logArea = document.getElementById("log-area");
    logArea.innerHTML = '<div class="log-placeholder">已清空</div>';
}

function browseDir() {
    const input = document.getElementById("video_dir");
    // 使用 prompt 作为简单替代
    const path = prompt("输入视频目录的完整路径:");
    if (path) input.value = path;
}


// ============ Prompt Lab ============

let currentPromptPath = "";
let originalPromptContent = "";
const PROMPT_BASE = "/prompts/";

// prompt 文件 → API 映射
const PROMPT_API_MAP = {
    "describe_role_ack.txt":   {api: "gemini", label: "描述角色 Gemini (确认)", file_support: true},
    "describe_role_desc.txt":  {api: "gemini", label: "描述角色 Gemini (描述)", file_support: true},
    "plan_deepseek.txt":       {api: "deepseek", label: "运营 DeepSeek (方案)", file_support: false},
    "validate_prompt.txt":     {api: "gemini", label: "描述角色 Gemini (验证)", file_support: true},
    "editor_prompt.txt":       {api: "gemini", label: "剪辑师 Gemini (命令)", file_support: false},
    "fixer_prompt.txt":        {api: "deepseek", label: "修复 DeepSeek (修复)", file_support: false},
    "plan_prompt.txt":         {api: "gemini", label: "Gemini (旧规划)", file_support: false},
};

function onPromptSelect() {
    const path = document.getElementById("prompt-select").value;
    if (!path) {
        document.getElementById("prompt-editor").value = "";
        document.getElementById("api-target").textContent = "—";
        document.getElementById("response-area").innerHTML = '<span class="placeholder">选择 prompt 后点击「发送测试」</span>';
        return;
    }

    currentPromptPath = path;
    const fileName = path.split("/").pop();
    const info = PROMPT_API_MAP[fileName] || {api: "gemini", label: "Gemini", file_support: false};

    document.getElementById("api-target").textContent = info.label;
    document.getElementById("api-target").style.color = info.api === "gemini" ? "#4fc3f7" : "#ffb74d";

    // 文件附件：仅 Gemini 支持
    const attachRow = document.getElementById("attach-file").closest(".form-row");
    attachRow.style.display = info.file_support ? "flex" : "none";

    // system prompt badge
    const sysBadge = document.getElementById("system-badge");
    sysBadge.style.display = fileName === "plan_deepseek.txt" || fileName === "fixer_prompt.txt" ? "inline" : "none";

    loadPromptContent(path);
}

function loadPromptContent(path) {
    fetch(`/api/prompts/content?path=${encodeURIComponent(path)}`)
        .then(r => { if (!r.ok) throw new Error(`HTTP ${r.status}`); return r.json(); })
        .then(data => {
            if (data.content) {
                document.getElementById("prompt-editor").value = data.content;
                originalPromptContent = data.content;
            }
            updateBadge(path);
        })
        .catch(e => {
            document.getElementById("prompt-editor").value = `// 无法加载: ${e}`;
        });
}

function updateBadge(path) {
    fetch(`/api/prompts/content?path=${encodeURIComponent(path.replace('.txt', '.approved'))}`)
        .then(r => { if (!r.ok) throw new Error(`HTTP ${r.status}`); return r.json(); })
        .then(data => {
            const badge = document.getElementById("prompt-status-badge");
            if (data.content) {
                badge.textContent = "✓ 已批准";
                badge.className = "badge approved";
            } else {
                badge.textContent = "未审批";
                badge.className = "badge";
            }
        })
        .catch(() => {});
}

function savePrompt() {
    const content = document.getElementById("prompt-editor").value;
    if (!currentPromptPath) { alert("请先选择一个 prompt 文件"); return; }
    fetch("/api/prompts/content", {
        method: "PUT",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({path: currentPromptPath, content: content}),
    })
    .then(r => { if (!r.ok) throw new Error(`HTTP ${r.status}`); return r.json(); })
    .then(data => {
        if (data.status === "saved") {
            originalPromptContent = content;
            showToast("✅ 已保存");
        }
    })
    .catch(e => alert("保存失败: " + e));
}

function resetPrompt() {
    document.getElementById("prompt-editor").value = originalPromptContent;
}

function browseFile() {
    const path = prompt("输入文件的完整路径:");
    if (path) document.getElementById("attach-file").value = path;
}

function sendTest() {
    const editor = document.getElementById("prompt-editor");
    const promptText = editor.value;
    if (!promptText.trim()) { alert("prompt 内容为空"); return; }

    // 先自动保存
    if (currentPromptPath) {
        fetch("/api/prompts/content", {
            method: "PUT",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({path: currentPromptPath, content: promptText}),
        }).catch(() => {});
    }

    const responseArea = document.getElementById("response-area");
    const attachPath = document.getElementById("attach-file").value.trim();
    const attachCb = document.getElementById("attach-cb").checked;

    responseArea.textContent = "⏳ 发送中...";

    const fileName = currentPromptPath ? currentPromptPath.split("/").pop() : "";
    const info = PROMPT_API_MAP[fileName] || {api: "gemini", file_support: false};

    // 收集文件
    const files = [];
    if (attachPath && attachCb && info.file_support) {
        files.push(attachPath);
    }

    // system_prompt：只有 DeepSeek 的 plan/fixer 才有
    let systemPrompt = "";
    if (info.api === "deepseek") {
        // plan_deepseek.txt 整体作为 system_prompt
        systemPrompt = promptText;
    }

    const body = {
        prompt: info.api === "gemini" ? promptText : (systemPrompt ? "请根据上述要求生成方案" : promptText),
        system_prompt: systemPrompt,
        model: info.api === "gemini" ? "gemini-3-flash" : "deepseek/deepseek-v3",
    };
    if (files.length > 0) body.files = files;

    fetch("/api/prompts/test", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(body),
    })
    .then(r => { if (!r.ok) throw new Error(`HTTP ${r.status}`); return r.json(); })
    .then(data => {
        if (data.response) {
            responseArea.textContent = data.response;
        } else if (data.error) {
            responseArea.textContent = "❌ 错误: " + data.error;
        }
        // 显示 conversation_id
        if (data.conversation_id) {
            const cidEl = document.getElementById("conv-id-display");
            cidEl.textContent = "会话: " + data.conversation_id.substring(0, 20) + "...";
            cidEl.style.display = "inline";
        }
    })
    .catch(e => {
        responseArea.textContent = "❌ 请求失败: " + e;
    });
}

function approvePrompt() {
    if (!currentPromptPath) return;
    fetch("/api/prompts/approve", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({path: currentPromptPath}),
    })
    .then(r => { if (!r.ok) throw new Error(`HTTP ${r.status}`); return r.json(); })
    .then(data => {
        if (data.status === "approved") {
            updateBadge(currentPromptPath);
            showToast("✓ 已批准");
        }
    });
}

// 页面加载时初始化 Prompt Lab
document.addEventListener("DOMContentLoaded", function() {
    // Pipeline 页面：如果流水线在运行，启动轮询
    if (document.getElementById("btn-start")) {
        fetch("/api/pipeline/status")
            .then(r => r.json())
            .then(s => { if (s.running) startCommandPolling(); })
            .catch(() => {});
    }
    if (document.getElementById("prompt-select")) {
        // 加载 prompt 文件列表
        fetch("/api/prompts")
            .then(r => { if (!r.ok) throw new Error(`HTTP ${r.status}`); return r.json(); })
            .then(files => {
                const sel = document.getElementById("prompt-select");
                sel.innerHTML = '<option value="">— 请选择 —</option>';
                files.forEach(f => {
                    const opt = document.createElement("option");
                    opt.value = f.path;
                    // 移除 .txt 后缀显示更干净
                    const displayName = f.path.replace('.txt', '');
                    const info = PROMPT_API_MAP[f.path.split("/").pop()] || {};
                    const tag = info.api === "gemini" ? "🔵" : "🟠";
                    opt.textContent = `${tag} ${displayName}`;
                    sel.appendChild(opt);
                });
            });
    }
    if (document.getElementById("project-list")) {
        loadProjects();
    }
});

// Toast 通知
function showToast(msg) {
    const el = document.getElementById("toast");
    if (!el) return;
    el.textContent = msg;
    el.classList.add("show");
    clearTimeout(el._timer);
    el._timer = setTimeout(() => el.classList.remove("show"), 2000);
}


// ============ Projects 页 ============

function loadProjects() {
    const container = document.getElementById("project-list");
    container.innerHTML = "<div class='placeholder'>加载中...</div>";

    fetch("/api/projects")
        .then(r => { if (!r.ok) throw new Error(`HTTP ${r.status}`); return r.json(); })
        .then(projects => {
            if (projects.length === 0) {
                container.innerHTML = "<div class='placeholder'>暂无项目</div>";
                return;
            }
            let html = '<div class="project-grid">';
            projects.forEach(p => {
                html += `
                    <div class="project-card" onclick="showProject('${p.name}')">
                        <div>
                            <div class="project-name">📁 ${p.name}</div>
                            <div class="project-meta">${p.segments} 个片段 · ${p.outputs} 个输出 · 阶段: ${p.phase}</div>
                        </div>
                        <span style="color:#4a6cf7">→</span>
                    </div>
                `;
            });
            html += '</div>';
            container.innerHTML = html;
        })
        .catch(e => {
            container.innerHTML = `<div class="placeholder">加载失败: ${e}</div>`;
        });
}

function showProject(name) {
    document.getElementById("modal-title").textContent = `📁 ${name}`;
    const body = document.getElementById("modal-body");
    body.innerHTML = "<div class='placeholder'>加载中...</div>";
    document.getElementById("detail-modal").style.display = "flex";

    fetch(`/api/projects/${name}`)
        .then(r => { if (!r.ok) throw new Error(`HTTP ${r.status}`); return r.json(); })
        .then(data => {
            let html = '<div class="file-tree">';
            html += buildFileTreeHTML(data.tree || [], name, "");
            html += '</div>';
            body.innerHTML = html;
        })
        .catch(e => {
            body.innerHTML = `<div class='placeholder'>加载失败: ${e}</div>`;
        });
}

function buildFileTreeHTML(items, projectName, prefix) {
    let html = "<ul>";
    items.forEach(item => {
        if (item.type === "dir") {
            html += `<li class="dir">📁 ${item.name}`;
            if (item.children) {
                html += buildFileTreeHTML(item.children, projectName, prefix + "/" + item.name);
            }
            html += "</li>";
        } else {
            const path = prefix ? prefix + "/" + item.name : item.name;
            const sizeStr = item.size > 1024 ? `${(item.size/1024).toFixed(1)} KB` : `${item.size} B`;
            html += `<li class="file" onclick="openFile('${projectName}', '${path}')">📄 ${item.name} <span style="color:#aaa;font-size:12px">(${sizeStr})</span></li>`;
        }
    });
    html += "</ul>";
    return html;
}

function openFile(projectName, path) {
    const body = document.getElementById("modal-body");
    body.innerHTML = "<div class='placeholder'>加载中...</div>";

    fetch(`/api/projects/${projectName}/file?path=${encodeURIComponent(path)}`)
        .then(r => { if (!r.ok) throw new Error(`HTTP ${r.status}`); return r.json(); })
        .then(data => {
            body.innerHTML = `
                <div style="margin-bottom:12px;font-weight:600">📄 ${path}</div>
                <div class="file-content">${escapeHtml(data.content || data.error || '无内容')}</div>
            `;
        })
        .catch(e => {
            body.innerHTML = `<div class='placeholder'>加载失败: ${e}</div>`;
        });
}

function closeModal() {
    document.getElementById("detail-modal").style.display = "none";
}

function escapeHtml(str) {
    const div = document.createElement("div");
    div.textContent = str;
    return div.innerHTML;
}

// ============ 命令审核 ============

let cmdPollTimer = null;

function startCommandPolling() {
    if (cmdPollTimer) clearInterval(cmdPollTimer);
    cmdPollTimer = setInterval(checkPendingCommand, 2000);
    checkPendingCommand();
}

function stopCommandPolling() {
    if (cmdPollTimer) { clearInterval(cmdPollTimer); cmdPollTimer = null; }
}

async function checkPendingCommand() {
    try {
        const videoDir = document.getElementById('video_dir').value.trim();
        if (!videoDir) return;
        const resp = await fetch('/api/pipeline/pending-command?dir=' + encodeURIComponent(videoDir));
        const data = await resp.json();
        const card = document.getElementById('command-review-card');
        if (!card) return;

        if (data.pending) {
            card.style.display = 'block';
            document.getElementById('command-editor').value = data.command;
            document.getElementById('cmd-content-name').textContent = '📄 ' + (data.content_name || '未命名');
            document.getElementById('cmd-status-badge').textContent = '待审核';
        } else {
            card.style.display = 'none';
        }
    } catch(e) {}
}

async function approveCommand() {
    const cmd = document.getElementById('command-editor').value;
    if (!cmd.trim()) { alert('命令为空'); return; }
    const videoDir = document.getElementById('video_dir').value.trim();
    if (!videoDir) { alert('请输入视频目录'); return; }

    document.getElementById('cmd-status-badge').textContent = '运行中...';
    try {
        const resp = await fetch('/api/pipeline/approve-command', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({command: cmd, dir: videoDir}),
        });
        const data = await resp.json();
        if (data.status === 'approved') {
            document.getElementById('cmd-status-badge').textContent = '已批准';
            document.getElementById('command-review-card').style.display = 'none';
        }
    } catch(e) {
        alert('批准失败: ' + e);
    }
}

async function rejectCommand() {
    document.getElementById('cmd-status-badge').textContent = '驳回中...';
    const videoDir = document.getElementById('video_dir').value.trim();
    if (!videoDir) { alert('请输入视频目录'); return; }
    try {
        const resp = await fetch('/api/pipeline/reject-command', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({dir: videoDir}),
        });
        const data = await resp.json();
        if (data.status === 'rejected') {
            document.getElementById('cmd-status-badge').textContent = '已驳回';
            document.getElementById('command-review-card').style.display = 'none';
        }
    } catch(e) {
        alert('驳回失败: ' + e);
    }
}

// ============ 一键删除中间文件 ============

async function cleanupFiles() {
    const videoDir = document.getElementById("video_dir").value.trim();
    if (!videoDir) { alert("请输入视频目录路径"); return; }

    if (!confirm("确定删除所有中间文件吗？\n将删除：compressed / segments / descriptions / discussions / prompts / pending\n保留：原视频和 output 成片\n\n删除后项目将从 compress 阶段重新开始。")) {
        return;
    }

    try {
        const resp = await fetch("/api/pipeline/cleanup", {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({dir: videoDir}),
        });
        const data = await resp.json();
        if (data.status === "cleaned") {
            alert(`✅ 已删除中间文件：${data.deleted.join(", ")}\n项目已重置到 compress 阶段`);
            document.getElementById("status-text").textContent = "已清理，可重新运行";
            document.getElementById("start-phase").value = "compress";
        } else {
            alert("清理失败: " + (data.error || "未知错误"));
        }
    } catch(e) {
        alert("清理失败: " + e);
    }
}
