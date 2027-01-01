"use strict";
const el = (id) => document.getElementById(id);
function node(type, text, cls) {
  const n = document.createElement(type);
  if (text !== undefined) n.textContent = text;
  if (cls) n.className = cls;
  return n;
}
function button(parent, text, fn, cls) {
  const b = node("button", text, cls);
  b.type = "button";
  b.onclick = fn;
  parent.append(b);
  return b;
}
let timer;
function toast(msg) {
  clearTimeout(timer);
  el("message").textContent = msg;
  el("message").hidden = false;
  timer = setTimeout(() => (el("message").hidden = true), 5200);
}
async function api(url, body, method = "POST") {
  const opts = {};
  if (body) {
    opts.method = method;
    if (body instanceof FormData) opts.body = body;
    else {
      opts.headers = { "Content-Type": "application/json" };
      opts.body = JSON.stringify(body);
    }
  }
  const r = await fetch(url, opts);
  if (r.status === 401) location.assign("/login");
  const data = await r.json();
  if (!r.ok)
    throw new Error(
      Array.isArray(data.detail)
        ? data.detail.map((x) => x.msg).join(" / ")
        : data.detail,
    );
  return data;
}
window.addEventListener("unhandledrejection", (e) => toast(e.reason.message));
if (el("register")) {
  el("new").onclick = () => el("upload").showModal();
  el("cancel").onclick = () => el("upload").close();
  document.addEventListener("input", (e) => {
    if (e.target.id === "filter")
      document
        .querySelectorAll("tbody tr")
        .forEach(
          (row) =>
            (row.hidden = !row.textContent
              .toLowerCase()
              .includes(e.target.value.toLowerCase())),
        );
  });
  el("register").elements.kind.onchange = (e) =>
    (el("base").hidden = e.target.value === "BASE");
  el("register").onsubmit = async (e) => {
    e.preventDefault();
    const raw = Object.fromEntries(new FormData(e.target));
    const form = new FormData();
    form.append("file", raw.file);
    delete raw.file;
    raw.base_id = raw.kind === "BASE" ? null : Number(raw.base_id);
    raw.ends = raw.ends || null;
    raw.reuse = !!raw.reuse;
    form.append("metadata", JSON.stringify(raw));
    e.submitter.disabled = true;
    try {
      const r = await api("/api/snapshots", form);
      location.assign("/review/" + r.snapshot_id);
    } catch (error) {
      el("upload-error").hidden = false;
      el("upload-error").textContent = error.message;
    } finally {
      e.submitter.disabled = false;
    }
  };
}
if (el("review")) initReview();
async function initReview() {
  const base = "/api/snapshots/" + el("review").dataset.id;
  const {
    snapshot: s,
    active,
    chunks,
    jobs,
    reviews,
    targets,
    notices,
  } = await api(base);
  const editable = ["REVIEW", "REJECTED"].includes(s.state);
  const status = {
    PARSING: "正在处理",
    REVIEW: "待审核",
    REJECTED: "已驳回",
    APPROVED: "正在构建索引",
    READY: "待发布",
    PUBLISHED: "已发布",
    SUPERSEDED: "已被修订稿取代",
  };
  const issue = (x) => x.included && (x.issue || (s.base_id && !x.confirmed));
  const actions = el("actions"),
    notes = el("notes");
  el("state").textContent =
    status[s.state] + "　" + chunks.filter(issue).length + " 项待处理";
  for (const msg of s.notes) notes.append(node("p", msg));
  const job = jobs[0];
  if (job?.status === "FAILED") {
    notes.append(node("p", job.error, "warning"));
    button(actions, "重试任务", async () => {
      await api("/api/jobs/" + job.id + "/retry", {});
      location.reload();
    });
  } else if (job && ["RUNNING", "PENDING"].includes(job.status)) {
    notes.append(
      node(
        "p",
        "后台任务 #" +
          job.id +
          "　" +
          job.stage +
          "　" +
          job.status +
          "　每 4 秒刷新",
      ),
    );
    setTimeout(() => location.reload(), 4000);
  }
  for (const j of jobs)
    el("history").append(
      node(
        "p",
        "#" +
          j.id +
          "　" +
          j.stage +
          " / " +
          j.status +
          "　已尝试 " +
          j.attempts +
          " 次　" +
          (j.error || ""),
      ),
    );
  for (const a of reviews) {
    const d = node("details");
    d.append(
      node(
        "summary",
        new Date(a.created).toLocaleString() +
          "　" +
          a.actor +
          "　" +
          a.action +
          "　" +
          a.reason,
      ),
      node("p", JSON.stringify(a.details)),
    );
    el("history").append(d);
  }
  el("reload").onclick = () => location.reload();
  const carry = {};
  for (const n of notices) {
    const l = node("label", "补充通知版本 #" + n + " 的处理方式");
    const sel = node("select");
    for (const [k, v] of Object.entries({
      "": "请选择",
      KEEP: "继续适用",
      MERGED: "已并入整版",
      DROP: "废止",
    }))
      sel.add(new Option(v, k));
    sel.value = s.decisions[n] || "";
    sel.disabled = !editable;
    sel.onchange = () => (carry[n] = sel.value);
    l.append(sel);
    el("carry").append(l);
  }
  function action(title, action, desc, cls) {
    button(
      actions,
      title,
      () => {
        el("confirmTitle").textContent = title;
        el("confirmText").textContent = desc;
        el("dateLabel").hidden = action !== "stop";
        el("stopday").required = action === "stop";
        el("opreason").value = "";
        el("confirm").showModal();
        const request_id = crypto.randomUUID();
        el("confirmForm").onsubmit = async (e) => {
          e.preventDefault();
          e.submitter.disabled = true;
          const reason = el("opreason").value;
          try {
            const res =
              action === "release" || action === "stop"
                ? await api(base + "/release", {
                    expected_release: active,
                    request_id,
                    reason,
                    stop_from: action === "stop" ? el("stopday").value : null,
                  })
                : await api(base + "/" + action, {
                    revision: s.revision,
                    reason,
                    carry: action === "approve" ? carry : {},
                  });
            location.assign("/review/" + (res.snapshot_id || s.id));
          } catch (error) {
            el("confirm").close();
            toast(error.message);
          } finally {
            e.submitter.disabled = false;
          }
        };
      },
      cls,
    );
  }
  el("close").onclick = () => el("confirm").close();
  el("hide").onclick = () => el("details").close();
  if (editable) {
    if (s.baseline !== active)
      action(
        "更新基准",
        "rebase",
        "将按最新批次重新比对，需重新确认所有通知目标。",
      );
    action("驳回", "reject", "保留原文和修正记录，退回待修订。");
    action(
      "审核通过",
      "approve",
      "请确认收录范围、金额、单位、日期和例外都已经核对。审核通过仅生成索引，发布需要再次确认。",
      "primary",
    );
  }
  if (["PUBLISHED", "APPROVED", "READY"].includes(s.state))
    action("创建修订稿", "revise", "生成新的可编辑快照，原发布结果继续保留。");
  if (s.state === "READY")
    action(
      "确认发布",
      "release",
      "切换到新批次。各项标准按费用发生日生效。",
      "primary",
    );
  const stop = reviews.find((a) => a.action === "STOP");
  if (stop)
    notes.append(
      node("p", "从 " + stop.details.stop_from + " 起停用。历史依据仍可查。"),
    );
  if (s.state === "PUBLISHED" && !stop)
    action(
      "停用版本",
      "stop",
      "截断本版本及其关联通知从指定日期起的适用区间。没有替代标准的日期将提示核实，历史单据继续可查。",
    );
  if (editable || s.state === "READY")
    button(actions, "发布预览", async () => {
      const data = await api(
        base + "/preview?day=" + s.starts,
        editable ? { revision: s.revision, reason: "预览", carry } : null,
      );
      const box = el("result");
      box.replaceChildren(
        node(
          "h3",
          "发布明细 " +
            data.prior +
            " → " +
            data.next +
            "　生效日可用 " +
            data.effective.length +
            " 条",
        ),
      );
      for (const [title, entries] of [
        ["变更前", data.previous],
        ["变更后", data.changes],
      ]) {
        if (!entries.length) continue;
        box.append(node("h3", title));
        for (const change of entries) {
          const dates =
            change.start +
            " 起" +
            (change.end ? "，" + change.end + " 起失效" : "，长期");
          box.append(
            node(
              "p",
              change.key +
                "　" +
                dates +
                "　" +
                (change.removed ? "废止　" : "") +
                data.bodies[change.cid],
            ),
          );
        }
      }
      el("details").showModal();
    });
  let currentPage = 1,
    selected,
    seq = 0,
    objectUrl;
  async function page(n, src) {
    const id = ++seq;
    const res = await fetch(base + "/page/" + n);
    if (!res.ok) throw new Error("原件预览失败");
    const blob = await res.blob();
    if (id !== seq) return;
    if (objectUrl) URL.revokeObjectURL(objectUrl);
    objectUrl = URL.createObjectURL(blob);
    el("pdf").src = objectUrl;
    currentPage = n;
    el("page").textContent = n + " / " + s.pages;
    el("back").disabled = n === 1;
    el("next").disabled = n === s.pages;
    el("mark").hidden = true;
    if (!src) return;
    const w = Number(res.headers.get("X-Page-Width")),
      h = Number(res.headers.get("X-Page-Height"));
    const [x, y, r, b] =
      src.locator.box || (await api(base + "/source/" + src.block)).box;
    if (id !== seq) return;
    Object.assign(el("mark").style, {
      left: (x * 100) / w + "%",
      top: (y * 100) / h + "%",
      width: ((r - x) * 100) / w + "%",
      height: ((b - y) * 100) / h + "%",
    });
    el("mark").hidden = false;
    requestAnimationFrame(() => {
      const paper = document.querySelector(".paper");
      paper.scrollTop = Math.max(0, el("mark").offsetTop - 130);
    });
  }
  el("back").onclick = () => page(currentPage - 1);
  el("next").onclick = () => page(currentPage + 1);
  const allTargets = [...targets, ...chunks];
  function addLink(link = {}) {
    const line = node("div", undefined, "bar");
    const sel = node("select"),
      kind = node("select");
    for (const c of allTargets.filter(
      (c) => c.item_key !== selected.item_key && c.included !== false,
    ))
      sel.add(new Option(c.item_key + " " + c.body.slice(0, 30), c.item_key));
    for (const k of [
      "REFERENCE",
      "EXCEPTION",
      "MATERIAL",
      "REQUIRES",
      "CONSTRAINT",
      "DEFINITION",
    ])
      kind.add(new Option(k, k));
    if (link.key) sel.value = link.key;
    if (link.kind) kind.value = link.kind;
    line.append(sel, kind);
    button(line, "移除", () => line.remove());
    el("links").append(line);
  }
  el("addLink").onclick = () => addLink();
  function specFields(spec) {
    const box = el("spec");
    box.replaceChildren();
    const mode = node("select");
    mode.id = "kind";
    for (const [k, v] of Object.entries({
      "": "正文条款",
      LIMIT: "金额标准",
      CITY: "城市等级",
      SEAT: "席别与舱位",
    }))
      mode.add(new Option(v, k));
    mode.value = spec?.kind || "";
    const label = node("label", "条目类型");
    label.append(mode);
    box.append(label);
    const fields = node("div", undefined, "two");
    box.append(fields);
    function input(name, title, options) {
      const wrap = node("label", title),
        field = node(options ? "select" : "input");
      field.dataset.field = name;
      if (options)
        for (const [id, text] of Object.entries(options))
          field.add(new Option(text, id));
      if (spec?.[name] !== undefined) field.value = spec[name];
      wrap.append(field);
      fields.append(wrap);
      return field;
    }
    function render() {
      fields.replaceChildren();
      const k = mode.value;
      el("body").readOnly = !!k;
      el("bodyHelp").hidden = !k;
      if (!k) return;
      if (k === "CITY") input("province", "省份");
      else {
        input(
          "expense",
          "类别",
          k === "LIMIT"
            ? {
                HOTEL: "住宿费",
                MEAL_ALLOWANCE: "用餐补助",
                LOCAL_TRANSPORT: "市内交通",
              }
            : { TRAIN: "火车", FLIGHT: "飞机" },
        );
        input("grade", "职级组");
      }
      if (k !== "SEAT") {
        input(
          "city",
          k === "CITY" ? "城市（其他城市填 *）" : "限定城市（可空）",
        );
        input("tier", "城市等级", {
          "": "不限",
          T1: "一线",
          T2: "二线",
          T3: "三线",
          OTHER: "其他",
        });
      }
      if (k === "LIMIT") {
        input("mode", "方式", {
          CAP: "限额",
          FIXED: "定额",
          ACTUAL: "实报实销",
        });
        input("unit", "单位", { 间夜: "每间夜", 人晚: "每人晚", 天: "每天" });
        const m = input("fen", "金额（元）");
        m.type = "number";
        m.min = 0;
        m.step = ".01";
        m.value = spec?.fen == null ? "" : spec.fen / 100;
      }
      if (k === "SEAT") input("seat", "允许席别和限制");
    }
    mode.onchange = () => {
      spec = null;
      render();
    };
    render();
  }
  function pick(c) {
    selected = c;
    el("item").hidden = false;
    el("body").value = c.body;
    el("reason").value = "";
    el("included").checked = c.included;
    el("locator").textContent = c.path + " / " + c.item_key;
    el("issue").hidden = !issue(c);
    el("issue").textContent = c.issue || "请确认变更建议及原始目标。";
    el("hint").hidden = !c.suggestion;
    el("hint").textContent = c.suggestion
      ? "模型建议（须核对） " + JSON.stringify(c.suggestion)
      : "";
    document
      .querySelectorAll(".tags input")
      .forEach((i) => (i.checked = c.tags.includes(i.value)));
    el("fields").disabled = !editable;
    el("save").hidden = el("reasonLabel").hidden = !editable;
    el("sources").replaceChildren();
    c.sources.forEach((src, i) => {
      const p = src.locator;
      button(
        el("sources"),
        "P" +
          src.page +
          (p.col == null
            ? " · " + (i + 1)
            : " 行" + (p.row + 1) + " 列" + (p.col + 1)),
        (e) => {
          for (const b of el("sources").children) b.className = "";
          e.target.className = "selected";
          page(src.page, src);
        },
        i === 0 ? "selected" : "",
      );
    });
    page(c.sources[0].page, c.sources[0]);
    specFields(c.spec);
    el("links").replaceChildren();
    c.links.forEach(addLink);
    el("change").hidden = !s.base_id;
    if (s.base_id) {
      const data = c.confirmed || c.proposed || {};
      el("operation").value = data.action || "";
      el("expiry").value = data.expiry || "";
      const sel = el("target");
      sel.replaceChildren(new Option("请选择目标", ""));
      targets.forEach((t) =>
        sel.add(new Option(t.item_key + " " + t.body.slice(0, 46), t.item_key)),
      );
      sel.value = data.target || "";
      sel.onchange = () =>
        (el("before").textContent =
          targets.find((t) => t.item_key === sel.value)?.body || "");
      sel.onchange();
    }
    for (const b of el("choices").children)
      b.classList.toggle("selected", b.dataset.cid === String(c.id));
  }
  function filter() {
    const q = el("find").value.trim().toLowerCase(),
      mode = el("mode").value;
    const shown = chunks.filter(
      (c) =>
        ({
          all: true,
          issue: issue(c),
          in: c.included,
          out: !c.included,
          std: c.spec,
        })[mode] && (c.body + c.item_key + c.path).toLowerCase().includes(q),
    );
    el("choices").replaceChildren();
    el("total").textContent = shown.length + " / " + chunks.length + " 条";
    shown.forEach((c) => {
      const b = button(
        el("choices"),
        (issue(c) ? "待处理" : c.included ? "已收录" : "已排除") +
          "　P" +
          c.sources[0].page +
          "　" +
          c.body.slice(0, 48),
        () => pick(c),
      );
      b.dataset.cid = c.id;
    });
    if (shown.length)
      pick(shown.find((x) => x.id === selected?.id) || shown[0]);
    else el("item").hidden = true;
  }
  el("item").onsubmit = async (e) => {
    e.preventDefault();
    const spec = el("kind").value ? { kind: el("kind").value } : null;
    el("spec")
      .querySelectorAll("[data-field]")
      .forEach((x) => {
        if (x.value)
          spec[x.dataset.field] =
            x.dataset.field === "fen"
              ? Math.round(Number(x.value) * 100)
              : x.value;
      });
    const op = el("operation").value;
    const payload = {
      revision: s.revision,
      reason: el("reason").value,
      included: el("included").checked,
      body: el("body").value,
      tags: [...document.querySelectorAll(".tags input:checked")].map(
        (i) => i.value,
      ),
      spec,
      change:
        op && el("included").checked
          ? {
              action: op,
              target: op === "ADD" ? "" : el("target").value,
              expiry: el("expiry").value,
            }
          : null,
      links: [...el("links").children].map((line) => ({
        key: line.children[0].value,
        kind: line.children[1].value,
      })),
    };
    await api(base + "/items/" + selected.id, payload, "PUT");
    location.reload();
  };
  el("find").oninput = filter;
  el("mode").onchange = filter;
  if (chunks.length) {
    if (chunks.some(issue)) el("mode").value = "issue";
    filter();
  } else page(1);
}
if (el("query")) {
  const form = el("query"),
    out = el("output");
  async function lookup(mode) {
    const params = new URLSearchParams(new FormData(form));
    if (mode && !params.get("q").trim()) return toast("请填写检索词");
    params.set("semantic", String(mode === "semantic"));
    const r = await api((mode ? "/api/search?" : "/api/published?") + params);
    const status = {
      OK: "匹配成功",
      MISSING: "请补充或核实城市和职级",
      NO_BASIS: "无适用标准，请联系财务",
      AMBIGUOUS: "标准冲突，请联系财务",
    };
    out.replaceChildren(
      node(
        "h2",
        mode ? "检索到 " + r.hits.length + " 条依据" : status[r.status],
      ),
    );
    const all = mode
      ? r.hits
      : [r.standard, r.city_basis, ...r.clauses].filter(Boolean);
    for (const item of all) {
      const row = node("article");
      row.append(node("small", item.path));
      if (item.spec?.fen != null)
        row.append(
          node("strong", item.spec.fen / 100 + " 元 / " + item.spec.unit),
        );
      row.append(node("div", item.body));
      const evidence = node("div");
      button(
        row,
        "查看原文",
        async () => {
          const lines = await api(
            "/api/evidence/" + r.release_id + "/" + item.entry_id,
          );
          evidence.replaceChildren(
            ...lines.map((b) =>
              node(
                "p",
                b.title +
                  " " +
                  b.version +
                  " 第 " +
                  b.page +
                  " 页　" +
                  b.original,
              ),
            ),
          );
        },
        "link",
      );
      row.append(evidence);
      if (item.replaced_basis) {
        const old = item.replaced_basis;
        const historical = node("div");
        button(
          row,
          "查看被替换的依据（历史）",
          async () => {
            const parts = await api(
              "/api/evidence/" + old.release_id + "/" + old.entry_id,
            );
            historical.replaceChildren(
              node("p", "仅供追溯，当前标准见上方通知。"),
              ...parts.map((p) =>
                node(
                  "p",
                  p.title +
                    " " +
                    p.version +
                    " 第 " +
                    p.page +
                    " 页　" +
                    p.original,
                ),
              ),
            );
          },
          "link",
        );
        row.append(historical);
      }
      out.append(row);
    }
  }
  form.onsubmit = (e) => {
    e.preventDefault();
    lookup();
  };
  el("keyword").onclick = () => lookup("keyword");
  el("semantic").onclick = () => lookup("semantic");
}
