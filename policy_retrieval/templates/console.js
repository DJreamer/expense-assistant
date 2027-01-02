"use strict";
const el = id => document.getElementById(id);
let conversation = crypto.randomUUID();
function clearChat() {
    conversation = crypto.randomUUID();
    el("turns").replaceChildren();
    el("trace").textContent = "尚无请求";
    el("state").textContent = "";
}
for (const id of ["profile", "clock"]) el(id).onchange = clearChat;
el("clear").onclick = clearChat;
for (const b of el("examples").querySelectorAll("button")) {
    b.onclick = () => { el("question").value = b.textContent; el("question").focus(); };
}
function add(parent, tag, text) {
    const node = document.createElement(tag);
    node.textContent = text;
    parent.append(node);
    return node;
}
el("ask").onsubmit = async event => {
    event.preventDefault();
    const question = el("question").value.trim();
    if (!question || el("send").disabled) return;
    const controls = ["send","profile","clock","clear"].map(el);
    controls.forEach(c => c.disabled = true);
    el("state").textContent = "正在核对原文…";
    try {
        const res = await fetch("/api/v1/policy/ask?diagnostics=true", {
            method:"POST", headers:{"Content-Type":"application/json"},
            body:JSON.stringify({question, profile:el("profile").value, clock:el("clock").value,
                conversation_id:conversation})
        });
        if (!res.ok) throw new Error(String(res.status));
        const data = await res.json();
        const turn = add(el("turns"),"article","");
        add(turn,"strong",question);
        add(turn,"p",data.answer);
        for (const cite of data.citations) {
            const detail = add(turn,"details","");
            add(detail,"summary",cite.citation_id + " · " + cite.title + " " + cite.version + " · 第 " + cite.pages.join("、") + " 页");
            add(detail,"p",cite.excerpts.join("\n"));
            const a = add(detail,"a","回查原文坐标");
            a.href = cite.evidence_url;
            a.target = "_blank";
            a.rel = "noopener";
        }
        el("trace").textContent = JSON.stringify({status:data.status, release_id:data.release_id, ...data.diagnostics},null,2);
        el("question").value = "";
        el("state").textContent = data.warnings.length ? "部分结果需核实，请查看检索记录。" : "";
        el("turns").scrollTop = el("turns").scrollHeight;
    } catch {
        el("state").textContent = "查询失败，请检查登录状态及制度库连接后重试。";
    } finally { controls.forEach(c => c.disabled = false); }
};
