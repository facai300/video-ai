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
                phaseSelect.value = "slicing";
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

    safeFetchJSON("/api/pipeline/start", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({video_dir: videoDir, phase: startPhase}),
    })
    .then(data => {
        if (data.error) { alert(data.error); return; }
        document.getElementById("btn-start").disabled = true;
        document.getElementById("btn-stop").disabled = false;
        document.getElementById("status-text").textContent = "运行中...";
        document.getElementById("log-area").innerHTML = "";
        connectSSE();
    })
    .catch(e => alert("启动失败: " + e));
}

function stopPipeline() {
    safeFetchJSON("/api/pipeline/stop", {method: "POST"})
        .then(() => {
            document.getElementById("btn-start").disabled = false;
            document.getElementById("btn-stop").disabled = true;
            document.getElementById("status-text").textContent = "已停止";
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

const PHASE_ORDER = ["slicing", "describe", "discuss", "plan", "execute", "review"];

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

function onPhaseChange() {
    const phase = document.getElementById("phase-select").value;
    const roleGroup = document.getElementById("role-group");
    const roundGroup = document.getElementById("round-group");
    const attachRow = document.getElementById("attach-file-row");

    // 角色/轮次：仅 discuss 显示
    if (phase === "discuss") {
        roleGroup.style.display = "block";
        roundGroup.style.display = "block";
    } else {
        roleGroup.style.display = "none";
        roundGroup.style.display = "none";
    }

    // 文件附件：discuss 用描述文档，plan 用讨论文档
    if (phase === "discuss" || phase === "plan") {
        attachRow.style.display = "flex";
        const label = attachRow.querySelector(".label");
        const input = document.getElementById("attach-file");
        if (phase === "discuss") {
            label.textContent = "描述文档（Discuss）";
            input.placeholder = "projects/xxx/responses/descriptions.md";
        } else {
            label.textContent = "讨论文档（Plan）";
            input.placeholder = "projects/xxx/responses/discussions.md";
        }
    } else {
        attachRow.style.display = "none";
    }
    loadPrompt();
}

function onRoleChange() {
    loadPrompt();
}

function loadPrompt() {
    const phase = document.getElementById("phase-select").value;
    let path = "";

    if (phase === "discuss") {
        const role = document.getElementById("role-select").value;
        const round = document.getElementById("round-select").value;
        if (role) {
            path = `${role}.txt`;
        } else {
            path = `discuss_${round}.txt`;
        }
    } else {
        path = `${phase}_prompt.txt`;
    }

    currentPromptPath = path;
    fetch(`/api/prompts/content?path=${encodeURIComponent(path)}`)
        .then(r => { if (!r.ok) throw new Error(`HTTP ${r.status}`); return r.json(); })
        .then(data => {
            if (data.content) {
                document.getElementById("prompt-editor").value = data.content;
                originalPromptContent = data.content;
            }
            // 检查批准状态
            updateBadge(path);
        })
        .catch(e => {
            document.getElementById("prompt-editor").value = `// 无法加载: ${e}`;
        });
}

function updateBadge(path) {
    fetch(`/api/prompts/content?path=${path.replace('.txt', '.approved')}`)
        .then(r => { if (!r.ok) throw new Error(`HTTP ${r.status}`); return r.json(); })
        .then(data => {
            const badge = document.getElementById("prompt-status-badge");
            if (data.content) {
                badge.textContent = "✓ 已批准";
                badge.className = "badge approved";
            } else {
                badge.textContent = "未测试";
                badge.className = "badge";
            }
        })
        .catch(() => {});
}

function savePrompt() {
    const content = document.getElementById("prompt-editor").value;
    if (!currentPromptPath) { alert("没有选中的 prompt 文件"); return; }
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

function browseVideoFile() {
    const path = prompt("输入视频文件的完整路径:");
    if (path) document.getElementById("video-file").value = path;
}

function browseAttachFile() {
    const path = prompt("输入文档的完整路径:");
    if (path) document.getElementById("attach-file").value = path;
}

function autoDetectAttachFile() {
    const phase = document.getElementById("phase-select").value;
    const fileName = phase === "plan" ? "discussions.md" : "descriptions.md";

    fetch("/api/projects")
        .then(r => { if (!r.ok) throw new Error(`HTTP ${r.status}`); return r.json(); })
        .then(projects => {
            const found = [];
            const checks = projects.map(p =>
                fetch(`/api/projects/${p.name}/file?path=responses/${fileName}`)
                    .then(r => r.ok ? found.push(p.name) : null)
            );
            return Promise.all(checks).then(() => found);
        })
        .then(names => {
            if (names.length === 0) {
                alert(`没有找到 ${fileName}，请手动输入路径`);
                return;
            }
            document.getElementById("attach-file").value = `projects/${names[0]}/responses/${fileName}`;
        })
        .catch(() => alert("自动检测失败，请手动输入"));
}

function sendTest() {
    // 先自动保存当前内容到文件
    const editor = document.getElementById("prompt-editor");
    const promptText = editor.value;
    if (currentPromptPath) {
        fetch("/api/prompts/content", {
            method: "PUT",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({path: currentPromptPath, content: promptText}),
        }).catch(() => {}); // 静默保存，不影响测试
    }
    const responseArea = document.getElementById("response-area");
    const videoPath = document.getElementById("video-file").value.trim();
    const attachVideo = document.getElementById("attach-video").checked;
    const attachPath = document.getElementById("attach-file").value.trim();
    const attachFileCb = document.getElementById("attach-file-cb").checked;
    responseArea.textContent = "发送中...";

    // 确定 session_id
    let sessionId = "planner";
    const phase = document.getElementById("phase-select").value;
    if (phase === "discuss") {
        const role = document.getElementById("role-select").value;
        if (role) {
            const roleMap = {
                "roles/director": "director",
                "roles/audience": "audience",
                "roles/vfx": "vfx",
                "roles/special": "special",
            };
            sessionId = roleMap[role] || "planner";
        }
    }

    // 收集所有文件
    const files = [];
    if (videoPath && attachVideo) files.push(videoPath);
    if (attachPath && attachFileCb) files.push(attachPath);

    // 构造请求体
    const body = {prompt: promptText, session_id: sessionId};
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
        loadHistory();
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
            loadHistory();
        }
    });
}

function loadHistory() {
    fetch("/api/prompts")
        .then(r => { if (!r.ok) throw new Error(`HTTP ${r.status}`); return r.json(); })
        .then(files => {
            const tbody = document.querySelector("#history-table tbody");
            tbody.innerHTML = "";
            files.forEach(f => {
                const tr = document.createElement("tr");
                tr.innerHTML = `
                    <td>-</td>
                    <td>${f.label}</td>
                    <td>${f.path.endsWith('.approved') ? '✓ 已批准' : '待测试'}</td>
                `;
                tr.style.cursor = "pointer";
                tr.onclick = () => {
                    document.getElementById("phase-select").value = f.path.split("/")[0];
                    onPhaseChange();
                    currentPromptPath = f.path;
                    fetch(`/api/prompts/content?path=${encodeURIComponent(f.path)}`)
                        .then(r => { if (!r.ok) throw new Error(`HTTP ${r.status}`); return r.json(); })
                        .then(d => {
                            if (d.content) document.getElementById("prompt-editor").value = d.content;
                        });
                };
                tbody.appendChild(tr);
            });
        });
}

// 页面加载时初始化
document.addEventListener("DOMContentLoaded", function() {
    if (document.getElementById("phase-select")) {
        loadPrompt();
        loadHistory();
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
