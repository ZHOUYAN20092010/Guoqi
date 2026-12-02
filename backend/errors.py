"""
统一的业务异常。

约定：
- 业务代码只抛 ApiError(status, message)，其余异常交给 app.py 的全局中间件；
- 客户端永远只看到 {"error": "..."}，看不到堆栈、SQL、文件路径。

【加一种错误时】
直接 ApiError(409, "xxx 已存在") 即可，不用新建类；
需要更细的分类再加子类，并在 error_middleware 里补 except 分支。
"""

from __future__ import annotations


class ApiError(Exception):
    """可安全返回给客户端的状态码 + 提示文案。"""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
