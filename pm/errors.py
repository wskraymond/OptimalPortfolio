"""Structured tool and permission errors."""


class ToolError(Exception):
    def __init__(self, code, message, retryable=False, recovery=None, details=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.recovery = recovery or "Inspect the run trace and contract; do not guess a substitute result."
        self.details = details or {}

    def as_dict(self):
        return {
            "ok": False,
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
            "recovery": self.recovery,
            "details": self.details,
        }


class PermissionDenied(ToolError):
    def __init__(self, tool, message=None):
        super().__init__(
            code="permission_denied",
            message=message or f"Tool '{tool}' is forbidden by the harness.",
            retryable=False,
            recovery="Use only the tools listed in the run contract. Trading, broker login, and holdings writes are not available.",
            details={"tool": tool},
        )
