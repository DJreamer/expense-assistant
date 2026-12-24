"""示例 Runtime + 工具执行检查。固定策略复现 tool_calls 协议，不连接生成式模型。"""

from ledger import Problem, require, snapshot, event
from storage import transaction, dumps
from checks import OWNER, ORG
from policy import search
import json


def plan(intent, messages):
    """脚本模型按上一步的工具结果决定下一步。自然语言路由没有接入。"""
    replies = [m for m in messages if m["role"] == "tool"]
    if not replies:
        name = "search_policy" if intent == "query" else "check_expense"
    else:
        last = json.loads(replies[-1]["content"])
        if intent == "query":
            return None
        if last["state"] == "CHECKED":
            name = "prepare_draft"
        elif last["state"] == "DRAFT_READY":
            name = "request_confirmation"
        else:
            return None
    return {
        "id": "c" + str(len(replies) + 1),
        "type": "function",
        "function": {"name": name, "arguments": "{}"},
    }


class Runtime:
    def __init__(self, lab, live=False):
        self.lab, self.live = lab, live

    def execute(self, p, *, planner=plan, max_rounds=4, max_calls=3):
        task = p.get("task_id")
        query = p["intent"] == "query"
        raw = dumps(p)

        def replay(db):
            row = db.execute(
                "SELECT * FROM runs WHERE client_id=? AND owner=?", (p["client_id"], OWNER)
            ).fetchone()
            if row:
                require(row["request"] == raw, "MESSAGE_ID_CONFLICT")
                return dict(json.loads(row["response"]), replayed=True)

        with transaction(self.lab.path) as db:
            old = replay(db)
            if old:
                return old
            before = snapshot(db, task) if task else None
        if query:
            require(
                p.get("question") and not any(p.get(x) for x in ("invoice", "folio", "revision")),
                "QUERY_READ_ONLY",
                422,
            )
        else:
            require(not p.get("question"), "AMBIGUOUS_INTENT", 422)
            if before:
                require(not before["request_id"], "ALREADY_CONFIRMED")
                require(before["revision"] == p.get("revision"), "STALE_TASK")
            else:
                require(p.get("revision") is None, "NO_TASK_FOR_REVISION", 422)
            invoice = p.get("invoice") or (before or {}).get("invoice")
            folio = p.get("folio", (before or {}).get("folio"))
            require(invoice, "MISSING_INVOICE", 422)

        trace = []
        seen = set()
        turns = 0
        payload = None
        answer = None
        phase = "START"
        messages = [
            {"role": "user", "content": p.get("question") or "根据本轮绑定的附件预检，准备报销草稿"}
        ]
        for n in range(1, max_rounds + 1):
            turns = n
            call = planner(p["intent"], messages)
            if call is None:
                require(query and answer is not None, "INCOMPLETE_RUN")
                messages.append(
                    {
                        "role": "assistant",
                        "content": " ".join(x["quote"] for x in answer["evidence"])
                        or answer["message"],
                    }
                )
                break
            require(len(seen) < max_calls, "CALL_BUDGET")
            cid = call["id"]
            require(call["type"] == "function" and cid and cid not in seen, "BAD_CALL_ID")
            seen.add(cid)
            tool = call["function"]["name"]
            allowed = (
                {"search_policy"}
                if query
                else {"check_expense", "prepare_draft", "request_confirmation"}
            )
            require(tool in allowed, "TOOL_DENIED")
            # 附件和提问按已授权请求绑定，模型无权替换金额、员工、版本或文件。
            require(call["function"]["arguments"] == "{}", "BAD_PARAMETERS")
            messages.append({"role": "assistant", "tool_calls": [call]})
            terminal = False
            if tool == "search_policy":
                require(phase == "START", "BAD_STAGE")
                result = answer = search(p["question"], self.live)
                phase = answer["status"]
            elif tool == "check_expense":
                require(phase == "START", "BAD_STAGE")
                checked = self.lab.verify(invoice, folio)
                payload = checked.pop("payload", None)
                phase = checked["state"]
                terminal = phase != "CHECKED"
                result = checked
            elif tool == "prepare_draft":
                require(phase == "CHECKED" and payload, "PRECHECK_REQUIRED")
                phase = "DRAFT_READY"
                result = {"state": phase, "total_fen": payload["invoice"]["total_fen"]}
            else:
                require(phase == "DRAFT_READY", "DRAFT_REQUIRED")
                phase = "WAIT_CONFIRM"
                result = {"state": phase}
                terminal = True
            trace.append(dict(round=n, call_id=cid, tool=tool, result=phase))
            messages.append({"role": "tool", "tool_call_id": cid, "content": dumps(result)})
            if terminal:
                break
        else:
            raise Problem("ROUND_BUDGET")
        # 在短事务内同时提交任务、草稿、消息回放记录和事件。没有模型或财务请求占用数据库锁。
        with transaction(self.lab.path) as db:
            old = replay(db)
            if old:
                return old
            if not query:
                if before:
                    latest = snapshot(db, task)
                    require(
                        not latest["request_id"] and latest["revision"] == before["revision"],
                        "STALE_TASK",
                    )
                if payload:
                    i = payload["invoice"]
                    used = db.execute(
                        "SELECT status FROM actions WHERE org=? AND kind=? AND number=?",
                        (ORG, i["kind"], i["number"]),
                    ).fetchone()
                    if used:
                        raise Problem("DUPLICATE" if used[0] == "SUBMITTED" else "IN_USE")
                rev = before["revision"] + 1 if before else 1
                small = {k: v for k, v in checked.items() if k != "state"}
                if payload:
                    small.update(total_fen=payload["invoice"]["total_fen"])
                fields = (invoice, folio, rev, phase, dumps(small))
                if task:
                    db.execute(
                        "UPDATE tasks SET invoice=?,folio=?,revision=?,phase=?,summary=? WHERE id=?",
                        (*fields, task),
                    )
                else:
                    task = db.execute(
                        "INSERT INTO tasks(invoice,folio,revision,phase,summary,owner) VALUES(?,?,?,?,?,?)",
                        (*fields, OWNER),
                    ).lastrowid
                if phase == "WAIT_CONFIRM":
                    db.execute("INSERT INTO drafts VALUES(?,?,?)", (task, rev, dumps(payload)))
            obj = snapshot(db, task) if task else None
            resp = dict(
                task=obj,
                trace=trace,
                answer=answer,
                rounds=turns,
                tool_calls=len(trace),
                llm_requests=0,
                runtime=(
                    "COMPLETED"
                    if query
                    else ("WAITING_CONFIRMATION" if phase == "WAIT_CONFIRM" else "PAUSED")
                ),
                replayed=False,
            )
            for e in trace:
                event(
                    db,
                    task,
                    e["tool"],
                    "模拟第 " + str(e["round"]) + " 轮 · " + e["call_id"] + " → " + e["result"],
                )
            event(
                db,
                task,
                "结束本轮",
                resp["runtime"] + " · " + str(turns) + " 轮 / " + str(len(trace)) + " 次工具",
            )
            db.execute(
                "INSERT INTO runs VALUES(?,?,?,?)", (p["client_id"], OWNER, raw, dumps(resp))
            )
            return resp
