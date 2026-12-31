"""同步问答和后台任务提交共享每个已认证用户的固定窗口额度。"""

import logging
from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException, Request
from redis import RedisError

from repoagent.api.auth import Principal, unauthorized
from repoagent.core.logger import record

MAX_REQUESTS = 3
WINDOW_SECONDS = 5

# 在同一段 Lua 中计数和设置过期时间。后续请求不会延长窗口。
# Retry-After 需向上取整，避免客户端按响应头重试时窗口尚未结束。
LIMIT_SCRIPT = """
local count = redis.call("INCR", KEYS[1])
if count == 1 then
    redis.call("EXPIRE", KEYS[1], ARGV[2])
end
if count > tonumber(ARGV[1]) then
    local ms = redis.call("PTTL", KEYS[1])
    return math.max(1, math.ceil(ms / 1000))
end
return 0
"""


def check_limit(request: Request, user_id: Principal) -> UUID | None:
    client = request.app.state.redis
    if client is None:
        return user_id
    if user_id is None:
        raise unauthorized()

    try:
        wait = client.eval(
            LIMIT_SCRIPT,
            1,
            f"repoagent:ask:{user_id.hex}",
            MAX_REQUESTS,
            WINDOW_SECONDS,
        )
    except RedisError as exc:
        record("rate_limit.unavailable", logging.ERROR, error_type=type(exc).__name__)
        raise HTTPException(503, "限流服务暂不可用") from exc
    if wait:
        record("rate_limit.rejected", logging.WARNING)
        raise HTTPException(429, "请求过于频繁", headers={"Retry-After": str(wait)})
    return user_id


LimitedUser = Annotated[UUID | None, Depends(check_limit)]
