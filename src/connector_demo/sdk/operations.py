from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Callable, Iterator, Sequence

from .messages import ProtocolError, json_snapshot, validate_message


@dataclass(frozen=True)
class _OperationContext:
    emit: Callable[[dict], None]
    selected_tables: frozenset[str]


_context: ContextVar[_OperationContext | None] = ContextVar("operation_context", default=None)


def _current_context() -> _OperationContext:
    context = _context.get()
    if context is None:
        raise RuntimeError("SDK operations must run inside a connector execution context")
    return context


@contextmanager
def operation_context(
    emit: Callable[[dict], None], selected_tables: Sequence[str]
) -> Iterator[None]:
    if not callable(emit):
        raise TypeError("emit must be callable")
    if isinstance(selected_tables, (str, bytes)):
        raise TypeError("selected_tables must be a sequence of table names")
    selected = frozenset(selected_tables)
    if any(not isinstance(table, str) or not table.strip() for table in selected):
        raise ProtocolError("Selected table names must be nonempty strings")
    token = _context.set(_OperationContext(emit=emit, selected_tables=selected))
    try:
        yield
    finally:
        _context.reset(token)


class Operations:
    @staticmethod
    def upsert(table: str, data: dict) -> None:
        context = _current_context()
        message = {"type": "UPSERT", "table": table, "data": data}
        validate_message(message)
        if table not in context.selected_tables:
            raise ProtocolError(f"Cannot emit an unselected table: {table}")
        context.emit(json_snapshot(message))

    @staticmethod
    def checkpoint(state: dict) -> None:
        context = _current_context()
        message = {"type": "CHECKPOINT", "state": state}
        validate_message(message)
        context.emit(json_snapshot(message))

    @staticmethod
    def is_selected(table: str) -> bool:
        context = _current_context()
        if not isinstance(table, str) or not table.strip():
            raise ProtocolError("Table name must be a nonempty string")
        return table in context.selected_tables


op = Operations
