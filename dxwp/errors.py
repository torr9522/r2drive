class HttpError(Exception):
    def __init__(self, status, message, headers=None, code=None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.headers = headers
        self.code = code or default_error_code(status)


def default_error_code(status):
    mapping = {
        400: "BAD_REQUEST",
        401: "UNAUTHORIZED",
        403: "FORBIDDEN",
        404: "NOT_FOUND",
        405: "METHOD_NOT_ALLOWED",
        409: "CONFLICT",
        410: "GONE",
        413: "PAYLOAD_TOO_LARGE",
        416: "RANGE_NOT_SATISFIABLE",
        429: "RATE_LIMITED",
        460: "CHECKSUM_MISMATCH",
        500: "INTERNAL_ERROR",
        503: "SERVICE_UNAVAILABLE",
        507: "INSUFFICIENT_STORAGE",
    }
    return mapping.get(int(status), "ERROR")
