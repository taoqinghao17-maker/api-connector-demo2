"""Public errors for connector code and the HTTP/Reader runtime.

Messages are safe summaries, not containers for raw response bodies or credentials.
Existing RuntimeError handlers continue to work with these subclasses.
"""


class BusinessError(RuntimeError):
    """An API-specific failure declared by the connector, even after HTTP 200.

    Supply a safe, actionable message and, optionally, the documented business
    code. The SDK cannot infer business success from arbitrary API payloads.
    """

    def __init__(self, message, *, code=None):
        self.code = code
        super().__init__(message if code is None else f"{message} (business code={code})")


class HttpRequestError(RuntimeError):
    """A transport failure with safe metadata for callers and diagnostics."""

    def __init__(self, message, *, method, path, status_code=None, attempts=1, retry_after=None):
        self.method = method
        self.path = path
        self.status_code = status_code
        self.attempts = attempts
        self.retry_after = retry_after
        super().__init__(message)


class ReaderError(RuntimeError):
    """The Reader, execution stage, and one-based location of a failure."""

    def __init__(self, reader, phase, error, *, slice_index=None, page=None):
        self.reader = reader
        self.phase = phase
        self.slice_index = slice_index
        self.page = page
        self.original_error = error
        location = f"Reader {reader}: {phase} phase"
        if slice_index is not None:
            location += f", slice {slice_index}"
        if page is not None:
            location += f", page {page}"
        super().__init__(f"{location}: {error}")
