import logging
import unittest

from connector_demo.runtime.source_runner import execute_source
from connector_demo.sdk import ProtocolError, ReadContext, Source, Table


def no_read(ctx):
    pass


def table(name="items", read=no_read, schema=None, sync_type="incremental"):
    return Table(
        name=name, schema=schema or {"id": "STRING"}, primary_key=["id"],
        sync_type=sync_type, read=read,
    )


class SourceSDKTests(unittest.TestCase):
    def test_invalid_table_definitions_and_callbacks_fail_before_read(self):
        def generated(ctx):
            yield {}

        async def asynchronous(ctx):
            pass

        for callback in (None, generated, asynchronous):
            with self.subTest(callback=callback), self.assertRaises(TypeError):
                table(read=callback)
        with self.assertRaises(ProtocolError):
            table(sync_type="anything")
        with self.assertRaises(ProtocolError):
            table(schema={"other": "STRING"})
        with self.assertRaises(ProtocolError):
            Source(name="duplicate", tables=[table(), table()])

    def test_token_is_required_without_echoing_values_and_defaults_are_applied(self):
        source = Source(name="test", tables=[table()], parameters={
            "token": {"type": "secret", "required": True},
            "page_size": {"type": "integer", "default": 10},
        })
        for values in ({}, {"token": ""}, {"token": 123}):
            with self.subTest(values=values), self.assertRaises(ProtocolError):
                source.configuration(values)
        self.assertEqual(source.configuration({"token": "demo"}), {"token": "demo", "page_size": 10})

    def test_json_schema_required_fields_types_and_datetime_are_checked(self):
        definition = table(schema={
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "count": {"type": "integer"},
                "at": {"type": ["string", "null"], "format": "date-time"},
            },
            "required": ["id", "count", "at"],
            "additionalProperties": False,
        })
        messages = []
        context = ReadContext(
            config={}, tables=[definition], resources={}, state={},
            emit=messages.append, checkpoint=lambda state: None, logger=logging.getLogger("test"),
        )
        record = {"id": "1", "count": 2, "at": "2026-12-08T10:00:00Z"}
        context.emit(table="items", record=record)
        record["count"] = 999
        self.assertEqual(messages[0]["data"]["count"], 2)
        for invalid in (
            {"id": "1"},
            {"id": "1", "count": True, "at": None},
            {"id": "1", "count": 1, "at": "yesterday"},
            {"id": "1", "count": 1, "at": None, "unknown": "bad"},
        ):
            with self.subTest(record=invalid), self.assertRaises(ProtocolError):
                context.emit(table="items", record=invalid)
        context.close()
        with self.assertRaises(RuntimeError):
            context.emit(table="items", record={"id": "1"})

    def test_selecting_a_different_output_does_not_reuse_shared_cursor(self):
        seen = []
        messages = []

        def shared(ctx):
            seen.append((ctx.selected_tables, dict(ctx.state)))
            ctx.checkpoint({"cursor": ctx.state.get("cursor", 0) + 1})

        source = Source(name="test", tables=[table("a", shared), table("b", shared)])
        execute_source(source, {}, ["a"], {}, messages.append)
        state = messages[-1]["state"]
        execute_source(source, {}, ["a", "b"], state, messages.append)
        state = messages[-1]["state"]
        execute_source(source, {}, ["a"], state, messages.append)
        self.assertEqual(seen, [
            (frozenset({"a"}), {}), (frozenset({"a", "b"}), {}),
            (frozenset({"a"}), {"cursor": 1}),
        ])
        self.assertEqual(len(messages[-1]["state"]["_read_states"]), 2)

    def test_same_bound_method_is_called_once(self):
        class Reader:
            calls = 0

            def read(self, ctx):
                self.calls += 1

        reader = Reader()
        source = Source(name="bound", tables=[table("a", reader.read), table("b", reader.read)])
        execute_source(source, {}, ["a", "b"], {}, lambda message: None)
        self.assertEqual(reader.calls, 1)

    def test_only_accessed_resources_are_opened_once(self):
        opened = []

        def read(ctx):
            self.assertIn("unrelated", ctx.resources)
            self.assertIs(ctx.resources["client"], ctx.resources["client"])

        source = Source(name="lazy", tables=[table(read=read)], resources={
            "client": lambda config: opened.append("used") or object(),
            "unrelated": lambda config: self.fail("unselected reader opened a client"),
        })
        execute_source(source, {}, ["items"], {}, lambda message: None)
        self.assertEqual(opened, ["used"])

    def test_resource_is_closed_when_a_later_factory_fails(self):
        events = []

        class Client:
            def close(self):
                events.append("closed")

        def failing_factory(config):
            raise RuntimeError("factory failed")

        def read(ctx):
            _ = ctx.resources["first"], ctx.resources["second"]

        source = Source(name="resources", tables=[table(read=read)], resources={
            "first": lambda config: Client(), "second": failing_factory,
        })
        with self.assertRaisesRegex(RuntimeError, "factory failed"):
            execute_source(source, {}, ["items"], {}, lambda message: None)
        self.assertEqual(events, ["closed"])

    def test_rejects_legacy_state_instead_of_silently_skipping_data(self):
        source = Source(name="state", tables=[table()])
        with self.assertRaisesRegex(ProtocolError, "previous Connector format"):
            execute_source(source, {}, ["items"], {"cursor": 20}, lambda message: None)

    def test_resource_cannot_suppress_read_failure(self):
        events = []

        class Client:
            def __enter__(self):
                return self

            def __exit__(self, error_type, error, traceback):
                events.append(error_type)
                return True

        def failed_read(ctx):
            self.assertIsInstance(ctx.resources["client"], Client)
            ctx.emit(table="items", record={"id": "partial"})
            raise RuntimeError("incomplete source")

        source = Source(
            name="failed", tables=[table(read=failed_read, sync_type="full_refresh")],
            resources={"client": lambda config: Client()},
        )
        with self.assertRaisesRegex(RuntimeError, "incomplete source"):
            execute_source(source, {}, ["items"], {}, lambda message: None)
        self.assertEqual(events, [RuntimeError])


if __name__ == "__main__":
    unittest.main()
