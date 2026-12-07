"""Errors of the gates package. The API turns them into the standard error envelope."""


class GateError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message
