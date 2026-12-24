"""可选的输入适配层。调用流式与非流式接口后，都向 run_agent 交付完整响应。"""
import json
import os
import time
import urllib.error
import urllib.request


def merge(chunks):
    """本课只请求一个候选答案。用工具的 index 拼片，完整消息用 id 关联结果。"""
    parts, calls, refusals = [], {}, []
    reason = None
    for chunk in chunks:
        choices = chunk.get("choices")
        if choices == []:  # 使用量统计块
            continue
        if not choices or len(choices) != 1 or reason is not None:
            raise ValueError("流式响应没有有效的单个候选项，或在结束后仍有数据")
        choice = choices[0]
        delta = choice.get("delta") or {}
        parts.append(delta.get("content") or "")
        refusals.append(delta.get("refusal") or "")
        for piece in delta.get("tool_calls") or []:
            i = piece.get("index")
            if type(i) is not int or i < 0:
                raise ValueError("分片缺少有效工具索引")
            call = calls.setdefault(i, {"function": {"name": "", "arguments": ""}})
            for key in ("id", "type"):
                if piece.get(key) is not None:
                    if key in call and call[key] != piece[key]:
                        raise ValueError("同一工具索引的元数据冲突")
                    call[key] = piece[key]
            fn = piece.get("function") or {}
            call["function"]["name"] += fn.get("name") or ""
            call["function"]["arguments"] += fn.get("arguments") or ""
        reason = choice.get("finish_reason")
    if reason is None or sorted(calls) != list(range(len(calls))):
        raise ValueError("响应提前中断或缺少工具分片，不分发本轮调用")
    message = {"role": "assistant", "content": "".join(parts) or None}
    if any(refusals):
        message["refusal"] = "".join(refusals)
    if calls:
        message["tool_calls"] = [calls[i] for i in sorted(calls)]
    return {"choices": [{"index": 0, "message": message, "finish_reason": reason}]}


def simulate_chunks(response):
    """把离线回复拆成交错分片，让两个工具的参数交替抵达。"""
    def part(delta, reason=None):
        return {"choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}

    choice = response["choices"][0]
    msg = choice["message"]
    yield part({"role": "assistant"})
    calls = msg.get("tool_calls", [])
    args = []
    for i, call in enumerate(calls):
        args.append(call["function"]["arguments"])
        yield part({"tool_calls": [{"index": i, "id": call["id"], "type": "function",
                                    "function": {"name": call["function"]["name"], "arguments": ""}}]})
    for pos in range(0, max(map(len, args), default=0), 5):
        for i, string in enumerate(args):
            if pos < len(string):
                yield part({"tool_calls": [{"index": i, "function": {"arguments": string[pos:pos+5]}}]})
    text = msg.get("content") or ""
    for pos in range(0, len(text), 5):
        yield part({"content": text[pos:pos+5]})
    yield part({}, choice["finish_reason"])


def read_sse(lines, deadline):
    """读取 Chat Completions 的单行 data 事件。中途断开时保守退出。"""
    for raw in lines:
        if time.monotonic() >= deadline:
            raise TimeoutError("等候模型分片超时")
        line = raw.decode("utf-8").strip()
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            return
        event = json.loads(data)
        if "error" in event:
            raise RuntimeError("模型服务在流式响应中返回错误")
        yield event
    raise ValueError("没有收到 [DONE]，未执行本轮工具")


def live(payload, deadline):
    """仅 --live 模式调用。只发送虚构样例和工具声明。"""
    key = os.environ.get("OPENAI_API_KEY")
    if not key:
        raise RuntimeError("在线模式需要设置 OPENAI_API_KEY。省略 --live 即可离线学习。")
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("模型请求已超时")
    request = urllib.request.Request(
        "https://api.openai.com/v1/chat/completions",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    request.add_unredirected_header("Authorization", "Bearer " + key)
    try:
        with urllib.request.urlopen(request, timeout=min(remaining, 30)) as result:
            if payload["stream"]:
                return merge(read_sse(result, deadline))
            return json.load(result)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"模型接口返回 HTTP {exc.code}，请核对模型的工具支持、权限及额度。") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError("模型服务连接失败，未自动重试。") from exc
