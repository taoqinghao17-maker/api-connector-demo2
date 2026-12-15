import inspect
from typing import Callable


class Connector:
    def __init__(self, *, schema: Callable, update: Callable):
        for name, callback in (("schema", schema), ("update", update)):
            if not callable(callback):
                raise TypeError(f"{name} must be callable")
            if (
                inspect.iscoroutinefunction(callback)
                or inspect.isasyncgenfunction(callback)
                or inspect.isgeneratorfunction(callback)
            ):
                raise TypeError(f"{name} must be a synchronous ordinary function")
        self.schema = schema
        self.update = update
