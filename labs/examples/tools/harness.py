"""按 register → schemas → invoke → execute 的顺序阅读。"""
import asyncio
import inspect
import json
from dataclasses import dataclass
from business import Blocked, require


@dataclass(frozen=True)
class Tool:
    fn: object
    kind: str
    writes: bool
    terminal: bool
    retry: int
    fields: tuple


REGISTRY = {}


def tool(kind, *, writes=False, terminal=False, retry=0):
    """装饰器只在模块导入时登记元数据，不执行函数。"""
    def register(fn):
        if fn.__name__ in REGISTRY:
            raise ValueError("工具重复注册")
        if retry and (writes or terminal or kind != "READ"):
            raise ValueError("只有允许重试的只读查询可配置重试")
        # 这个小例子只需要必填字符串。第一个参数 ctx 永远由后端提供。
        fields = tuple(inspect.signature(fn).parameters)[1:]
        REGISTRY[fn.__name__] = Tool(fn, kind, writes, terminal, retry, fields)
        return fn
    return register


@dataclass
class Context:
    flow: object
    revision: int
    scope: str
    policy_service: object

    def apply(self, name):
        return self.flow.apply(name, self.revision, self.scope)


@tool("READ", retry=1)
async def get_policy(ctx, city):
    """按城市查询住宿费限额。"""
    require(city == "上海", "CITY_NOT_IN_DEMO")
    return await ctx.policy_service(city)


@tool("READ")
def get_summary(ctx):
    """查看本人当前报销单的状态。"""
    return ctx.apply("get_summary")


@tool("CHECK", writes=True)
def check_expense(ctx):
    """逐晚校验金额并将业务状态写入数据库。"""
    return ctx.apply("check_expense")


@tool("WRITE", writes=True)
def prepare_draft(ctx):
    """依据预检通过的票据创建草稿。"""
    return ctx.apply("prepare_draft")


@tool("CONTROL", terminal=True)
def request_confirmation(ctx):
    """把当前草稿交给本人确认，结束本次自动执行。"""
    return ctx.apply("request_confirmation")


def schemas():
    """为固定的五个工具生成声明。用户身份、金额和权限不在参数中。"""
    result = []
    for name, spec in REGISTRY.items():
        result.append({"type": "function", "function": {
            "name": name, "description": inspect.getdoc(spec.fn), "strict": True,
            "parameters": {"type": "object", "additionalProperties": False,
                           "properties": {k: {"type":"string"} for k in spec.fields},
                           "required": list(spec.fields)}}})
    return result


def unique_keys(pairs):
    require(len(pairs) == len(dict(pairs)), "DUPLICATE_FIELD")
    return dict(pairs)


def parse(spec, raw):
    require(isinstance(raw, str), "INVALID_ARGUMENTS")
    try:
        args = json.loads(raw, object_pairs_hook=unique_keys)
    except (ValueError, RecursionError) as exc:
        raise Blocked("INVALID_JSON") from exc
    require(isinstance(args, dict) and set(args) == set(spec.fields), "INVALID_ARGUMENTS")
    require(all(isinstance(v, str) and v.strip() for v in args.values()), "INVALID_ARGUMENTS")
    return args


async def sample_policy(city):
    return {"city": city, "limit_fen": 40000}


class Harness:
    """每次 Run 建一个实例。上层 Runtime 仍负责整个任务的轮数和 Token 预算。"""
    def __init__(self, flow, *, policy_service=sample_policy, timeout=0.05, attempts=8):
        self.flow, self.service = flow, policy_service
        self.timeout, self.remaining = timeout, attempts
        self.seen, self.audit = set(), []
        self.closed = False

    async def invoke(self, calls, *, revision, scope):
        if self.closed:
            return {"next":"STOP", "code":"RUN_CLOSED"}
        result = await self._dispatch(calls, revision, scope)
        self.closed = result["next"] != "RETURN_TO_MODEL"
        return result

    async def _dispatch(self, calls, revision, scope):
        """同一轮可以有多个读取请求。带副作用和终局动作必须独占一批。"""
        ctx = Context(self.flow, revision, scope, self.service)
        stage = "batch"
        checked = []
        try:
            require(scope in {"query", "check", "prepare"}, "SCOPE_DENIED")
            require(isinstance(calls, list) and calls, "INVALID_BATCH")
            ids = set()
            for c in calls:
                require(isinstance(c, dict) and c.get("type") == "function", "INVALID_CALL")
                cid, fn = c.get("id"), c.get("function")
                require(isinstance(cid, str) and cid.strip() and isinstance(fn, dict), "INVALID_CALL")
                require(cid not in self.seen and cid not in ids, "DUPLICATE_CALL_ID")
                ids.add(cid)
                stage = cid
                name = fn.get("name")
                require(isinstance(name, str) and name in REGISTRY, "UNKNOWN_TOOL")
                spec = REGISTRY[name]
                require(len(calls) == 1 or not (spec.writes or spec.terminal), "MIXED_BATCH")
                args = parse(spec, fn.get("arguments"))
                self.flow.guard(self.flow.get(), name, revision, scope)
                checked.append((cid, name, spec, args))
            self.seen.update(ids)
            require(self.remaining >= len(checked), "ATTEMPT_LIMIT")
            # 全批先预留基础次数，重试只能再用剩余额度。
            self.remaining -= len(checked)
            results = []
            for cid, name, spec, args in checked:
                stage = cid
                data = await self.execute(ctx, cid, name, spec, args)
                if spec.terminal:
                    return {"next":"WAITING_CONFIRMATION", "card":data}
                results.append({"role":"tool", "tool_call_id":cid,
                                "content":json.dumps(data, ensure_ascii=False)})
            return {"next":"RETURN_TO_MODEL", "messages":results}
        except Blocked as exc:
            self.audit.append((stage, "BLOCKED", str(exc)))
            # 单个可修正的工具请求按原 ID 反馈，其他错误留给上层处理。
            if len(checked) == 0 and isinstance(calls, list) and len(calls) == 1 and str(exc) in {
                    "INVALID_ARGUMENTS", "INVALID_JSON", "PRECHECK_REQUIRED"}:
                self.seen.add(stage)
                return {"next":"RETURN_TO_MODEL", "messages":[
                    {"role":"tool", "tool_call_id":stage, "content":json.dumps({"error":str(exc)})}]}
            return {"next":"STOP", "code":str(exc)}
        except (asyncio.TimeoutError, TimeoutError):
            self.audit.append((stage, "FAILED", "TIMEOUT"))
            return {"next":"STOP", "code":"TIMEOUT"}
        except Exception as exc:
            # 示例只记录异常类型，避免把原始参数和内部错误细节发送给模型。
            self.audit.append((stage, "FAILED", type(exc).__name__))
            return {"next":"STOP", "code":"TOOL_ERROR"}

    async def execute(self, ctx, cid, name, spec, args):
        for attempt in range(spec.retry + 1):
            if attempt:
                require(self.remaining > 0, "ATTEMPT_LIMIT")
                self.remaining -= 1
            self.flow.guard(self.flow.get(), name, ctx.revision, ctx.scope)
            self.audit.append((cid, name, f"ATTEMPT_{attempt+1}"))
            try:
                data = spec.fn(ctx, **args)
                if inspect.isawaitable(data):
                    data = await asyncio.wait_for(data, self.timeout)
                self.audit.append((cid, name, "OK"))
                return data
            except (asyncio.TimeoutError, TimeoutError):
                if attempt == spec.retry:
                    raise
                self.audit.append((cid, name, "READ_TIMEOUT"))
                await asyncio.sleep(0.005)
