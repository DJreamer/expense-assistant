"""费控助手的 Function Calling 主循环，Python 3.10+。

先读 run_agent，再从文件所在目录运行 python expense_loop.py --step。
默认完全离线。所有单据均为虚构样例，任何模式都没有提交报销的能力。
"""
import argparse
import inspect
import json
import time


def dumps(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


class Stopped(RuntimeError):
    """没有得到可用的最终回答。调用方必须区分异常停止与正常结束。"""


def run_agent(complete, user, registry, *, model="demo-offline", stream=False,
              max_rounds=5, max_calls=8, seconds=90, log=print):
    """唯一的主循环。complete(payload, deadline) 返回完整的 Chat Completions 响应。"""
    messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]
    tools = [declare(fn) for fn in registry.values()]
    deadline = time.monotonic() + seconds
    calls_used = 0
    seen_ids = set()

    for turn in range(1, max_rounds + 1):
        # 1. 模型看到的是工具声明和到本轮为止的消息快照。
        check_time(deadline)
        payload = {"model": model, "messages": messages.copy(), "tools": tools,
                   "tool_choice": "auto", "stream": stream}
        log(f"\n第 {turn} 轮 | 发给模型 {len(messages)} 条消息")
        response = complete(payload, deadline)
        check_time(deadline)
        assistant, calls = unpack(response, seen_ids)
        messages.append(assistant)  # 2. 先保留整条 assistant 消息，包含它发起的所有调用。

        if not calls:
            log(f"正常结束 | 模型 {turn} 轮，工具请求 {calls_used} 次")
            return assistant["content"], messages

        # 3. 按整批预留预算。一次模型回复可以要求调用多个工具。
        if calls_used + len(calls) > max_calls:
            raise Stopped("工具次数预算不足，本批次未执行")
        calls_used += len(calls)
        for call in calls:  # 教学版按顺序分发，方便逐行调试。
            check_time(deadline)
            func = call["function"]
            log(f"  请求 {call['id']} | {func['name']} {func['arguments']}")
            result = dispatch(func, registry)
            # 4. 每个请求各自回一条 tool 消息。下一轮模型才看得到结果。
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": dumps(result)})
            log(f"  回填 {call['id']} | {dumps(result)}")

    raise Stopped("模型轮次耗尽，尚未生成最终回答")


def check_time(deadline):
    if time.monotonic() >= deadline:
        raise Stopped("本次任务已超时")


def unpack(response, seen_ids):
    """截断、拒答或调用编号不完整时，一律不执行本轮工具。"""
    try:
        choice = response["choices"][0]
        message, reason = choice["message"], choice["finish_reason"]
        if not isinstance(message, dict) or message.get("role") != "assistant":
            raise Stopped("消息角色异常")
        if message.get("refusal"):
            raise Stopped("模型拒绝了请求")
        calls = message.get("tool_calls", [])
        if calls is None:
            calls = []
        if not isinstance(calls, list):
            raise Stopped("工具调用列表格式异常")
        if reason == "stop" and not calls:
            if not isinstance(message.get("content"), str) or not message["content"].strip():
                raise Stopped("模型未给出有效回答")
        elif reason != "tool_calls" or not calls:
            raise Stopped(f"响应未正常结束或结构冲突，finish_reason={reason}")
        for call in calls:
            cid, fn = call["id"], call["function"]
            if not isinstance(cid, str) or not cid.strip() or cid in seen_ids:
                raise Stopped("工具调用编号缺失或重复")
            if (call["type"] != "function" or not isinstance(fn["name"], str)
                    or not fn["name"] or not isinstance(fn["arguments"], str)):
                raise Stopped("工具调用结构错误")
            seen_ids.add(cid)
        # 只把协议所需的字段带回下一轮。
        clean = {"role": "assistant", "content": message.get("content")}
        if calls:
            clean["tool_calls"] = calls
        return clean, calls
    except (KeyError, IndexError, TypeError) as exc:
        raise Stopped("模型响应缺少必要字段") from exc


def declare(fn):
    """本例所有参数都是必填字符串。用函数签名和文档字符串生成同一份声明。"""
    props = {name: {"type": "string"} for name in inspect.signature(fn).parameters}
    return {"type": "function", "function": {
        "name": fn.__name__, "description": inspect.getdoc(fn), "strict": True,
        "parameters": {"type": "object", "properties": props,
                       "required": list(props), "additionalProperties": False}}}


def dispatch(func, registry):
    """唯一的工具执行入口。可纠正的错误也按原调用 ID 回填给模型。"""
    fn = registry.get(func["name"])
    if fn is None:
        return {"error": "TOOL_NOT_ALLOWED"}
    try:
        args = json.loads(func["arguments"])
    except json.JSONDecodeError:
        return {"error": "INVALID_JSON"}
    expected = inspect.signature(fn).parameters
    if (not isinstance(args, dict) or set(args) != set(expected)
            or any(not isinstance(v, str) or not v.strip() for v in args.values())):
        return {"error": "INVALID_ARGUMENTS", "required_strings": list(expected)}
    try:
        return fn(**args)
    except TimeoutError:
        return {"error": "LOOKUP_TIMEOUT"}


# 以下是纯本地业务样例。假设后端已将数据限定在当前员工的这一笔费用。
CASES = ("normal", "over", "missing", "timeout", "unknown")
SYSTEM = (
    "你是只读费控助手。只能使用工具提供的事实。金额单位为分，回答时换算为元。"
    "核对住宿限额时先查行程、读附件，再用返回的两个编号调用 validate_expense。"
    "不得自造编号、用平均价判断、承诺审批或执行提交。缺明细时请用户补充。"
    "提交超时只按原请求号查单，查不到时说明待核实。请用简短中文回答。"
)


def make_case(case):
    if case not in CASES:
        raise ValueError(case)
    nightly = {"normal": [40000, 40000], "over": [45000, 35000],
               "missing": None}.get(case)
    denied = {"error": "NOT_FOUND_OR_NOT_AUTHORIZED"}

    def get_trip_record(city):
        """按城市查询本人唯一匹配的出差记录，返回 trip_id 和晚数。"""
        if city != "上海":
            return denied
        return {"trip_id": "TRIP_001", "city": city, "nights": 2}

    def parse_invoice(file_id):
        """读取上传附件的模拟票面及水单明细，返回 invoice_id。不做真伪查验。"""
        if file_id != "invoice_001":
            return denied
        return {"invoice_id": "INV_001", "total_fen": 80000, "nightly_fen": nightly}

    def validate_expense(trip_id, invoice_id):
        """用行程和票据编号逐晚核对住宿标准。只做预检。"""
        if (trip_id, invoice_id) != ("TRIP_001", "INV_001"):
            return denied
        # 金额和规则来自后端的演示数据，模型没有传入限额或修改金额的参数。
        limit = 40000
        if nightly is None or len(nightly) != 2 or sum(nightly) != 80000:
            return {"status": "NEED_DETAILS", "limit_fen": limit}
        over = [i for i, amount in enumerate(nightly, start=1) if amount > limit]
        return {"status": "OVER_LIMIT" if over else "PASS",
                "limit_fen": limit, "over_nights": over}

    def get_expense_status(request_id):
        """用已登记的提交请求号查原单。结果 UNKNOWN 时不得认定提交失败。"""
        if request_id != "K17":
            return denied
        if case == "unknown":
            return {"status": "UNKNOWN"}
        return {"expense_id": "R52", "status": "PENDING_APPROVAL"}

    if case in ("timeout", "unknown"):
        user = "提交报销时页面超时了，请帮我查一下原请求 K17 的结果。"
        available = [get_expense_status]
    else:
        user = "上海出差两晚，附件 invoice_001 合计 800 元。帮我核对住宿标准，先别提交。"
        available = [get_trip_record, parse_invoice, validate_expense]
    return user, {fn.__name__: fn for fn in available}


# 这部分只模拟模型，工具执行、参数检查、历史回填和终止条件都经过上面的真实代码。
def tool_call(cid, name, **kwargs):
    return {"id": cid, "type": "function", "function": {"name": name, "arguments": dumps(kwargs)}}


def reply(*calls, text=None):
    msg = {"role": "assistant", "content": text}
    if calls:
        msg["tool_calls"] = list(calls)
    return {"choices": [{"index": 0, "message": msg,
                         "finish_reason": "tool_calls" if calls else "stop"}]}


def offline(payload, deadline):
    """只认识本课的固定问题。下一步从本轮收到的 messages 取得数据。"""
    results = {m["tool_call_id"]: json.loads(m["content"])
               for m in payload["messages"] if m["role"] == "tool"}
    if any("error" in r for r in results.values()):
        return reply(text="未获取必要数据，请核对编号或稍后重试。")
    if not results:
        if payload["tools"][0]["function"]["name"] == "get_expense_status":
            return reply(tool_call("call_lookup", "get_expense_status", request_id="K17"))
        return reply(tool_call("call_trip", "get_trip_record", city="上海"),
                     tool_call("call_invoice", "parse_invoice", file_id="invoice_001"))
    if "call_lookup" in results:
        row = results["call_lookup"]
        if row["status"] == "UNKNOWN":
            return reply(text="原请求 K17 的结果仍待核实。请勿重复提交。")
        return reply(text=f"已查到原单 {row['expense_id']}，当前待审批。没有再次提交。")
    if "call_check" not in results:
        return reply(tool_call("call_check", "validate_expense",
                               trip_id=results["call_trip"]["trip_id"],
                               invoice_id=results["call_invoice"]["invoice_id"]))
    check = results["call_check"]
    limit = check["limit_fen"] // 100
    if check["status"] == "NEED_DETAILS":
        return reply(text="仅有总价，无法逐晚核对。请补充酒店水单，尚未提交。")
    prices = results["call_invoice"]["nightly_fen"]
    if check["status"] == "OVER_LIMIT":
        night = check["over_nights"][0]
        return reply(text=f"第 {night} 晚 {prices[night-1]//100} 元，超过每晚 {limit} 元的标准。尚未提交。")
    return reply(text=f"两晚分别为 {prices[0]//100} 元和 {prices[1]//100} 元，均未超过每晚 {limit} 元的标准。仅完成预检，尚未提交。")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--case", choices=CASES, default="normal", help="选择样例")
    p.add_argument("--step", action="store_true", help="每轮模型请求前暂停，回车继续")
    p.add_argument("--verbose", action="store_true", help="打印完整请求体及合并后的响应")
    p.add_argument("--max-rounds", type=int, default=5, help="模型轮次上限")
    p.add_argument("--max-calls", type=int, default=8, help="工具请求总数上限")
    p.add_argument("--stream", action="store_true", help="按流式分片接收，需同目录下的 chat_io.py")
    p.add_argument("--live", action="store_true", help="显式启用 OpenAI API，可能产生费用")
    p.add_argument("--model", help="在线模式下支持 Chat Completions 函数调用的模型 ID")
    opts = p.parse_args()
    if opts.live and not opts.model:
        p.error("--live 需要明确指定 --model")
    if opts.live or opts.stream:
        try:
            import chat_io
        except ImportError:
            p.error("在线或流式模式需要完整示例包中的 chat_io.py")

    def complete(payload, deadline):
        if opts.verbose:
            print("请求体", json.dumps(payload, ensure_ascii=False, indent=2))
        if opts.step:
            input("按回车运行本轮模型调用 … ")
        check_time(deadline)
        if opts.live:
            response = chat_io.live(payload, deadline)
        else:
            response = offline(payload, deadline)
            if opts.stream:
                response = chat_io.merge(chat_io.simulate_chunks(response))
        if opts.verbose:
            print("模型响应", json.dumps(response, ensure_ascii=False, indent=2))
        return response

    user, registry = make_case(opts.case)
    print("在线模型，演示数据" if opts.live else "离线模型，演示数据", "|", user)
    try:
        answer, _ = run_agent(complete, user, registry, model=opts.model if opts.live else "demo-offline",
                              stream=opts.stream, max_rounds=opts.max_rounds, max_calls=opts.max_calls,
                              seconds=600 if opts.step else 90)
    except (Stopped, ValueError, OSError, RuntimeError) as exc:
        print("已停止 |", exc)
        return 1
    print("回答 |", answer)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
