import unittest

from connector_demo.sdk import Connector, Operations as op, ProtocolError, operation_context
from connector_demo.sdk.messages import decode_message, encode_message, validate_schema


class SDKTests(unittest.TestCase):
    def test_operations_require_runtime_context(self):
        for operation in (
            lambda: op.upsert("tasks", {"id": "1"}),
            lambda: op.checkpoint({}),
            lambda: op.is_selected("tasks"),
        ):
            with self.assertRaises(RuntimeError):
                operation()

    def test_selection_and_message_snapshots(self):
        messages = []
        state = {"tasks": {"updated_at": "2026-01-01T00:00:00Z"}}
        record = {"id": "1", "metadata": {"name": "first"}}
        with operation_context(messages.append, ["tasks"]):
            self.assertTrue(op.is_selected("tasks"))
            self.assertFalse(op.is_selected("projects"))
            op.upsert("tasks", record)
            op.checkpoint(state)
            record["metadata"]["name"] = "changed"
            state["tasks"]["updated_at"] = "changed"
            with self.assertRaises(ProtocolError):
                op.upsert("projects", {"id": "1"})
        self.assertEqual(messages[0]["data"]["metadata"]["name"], "first")
        self.assertEqual(messages[1]["state"]["tasks"]["updated_at"], "2026-01-01T00:00:00Z")
        with self.assertRaises(RuntimeError):
            op.checkpoint({})

    def test_protocol_rejects_invalid_json_and_message_shapes(self):
        invalid_messages = [
            {"type": "UPSERT", "table": "tasks", "data": {"value": float("nan")}},
            {"type": "UPSERT", "table": "tasks", "data": {1: "wrong key"}},
            {"type": "UPSERT", "table": "tasks", "data": []},
            {"type": "CHECKPOINT", "state": []},
            {"type": "ACK", "checkpoint_id": True},
            {"type": "ACK", "checkpoint_id": "1", "records": -1},
            {"type": "UNKNOWN"},
        ]
        for message in invalid_messages:
            with self.subTest(message=message), self.assertRaises(ProtocolError):
                encode_message(message)
        for line in (
            '{"type":"CHECKPOINT","state":{"cursor":NaN}}',
            '{"type":"COMPLETE","type":"ERROR"}',
            '{"type":"CHECKPOINT","state":{"cursor":1e999}}',
            '[]',
            'not json',
        ):
            with self.subTest(line=line), self.assertRaises(ProtocolError):
                decode_message(line)

    def test_protocol_round_trip_preserves_unicode_and_escapes_newlines(self):
        message = {"type": "UPSERT", "table": "tasks", "data": {"name": "任务\n名称"}}
        encoded = encode_message(message)
        self.assertNotIn("\n", encoded)
        self.assertIn("任务", encoded)
        self.assertEqual(decode_message(encoded + "\n"), message)

    def test_schema_requires_known_types_and_declared_primary_keys(self):
        table = {"table": "tasks", "columns": {"id": "STRING"}, "primary_key": ["id"]}
        self.assertEqual(validate_schema([table]), [table])
        for schema in (
            [],
            [table, table],
            [{"table": "tasks", "columns": {"id": "TEXT"}, "primary_key": ["id"]}],
            [{"table": "tasks", "columns": {"id": "STRING"}, "primary_key": ["missing"]}],
        ):
            with self.subTest(schema=schema), self.assertRaises(ProtocolError):
                validate_schema(schema)

    def test_connector_rejects_callbacks_that_would_not_execute_normally(self):
        def schema(configuration):
            return []

        def generator_update(configuration, state):
            yield {}

        async def async_update(configuration, state):
            return None

        for callback in (None, generator_update, async_update):
            with self.subTest(callback=callback), self.assertRaises(TypeError):
                Connector(schema=schema, update=callback)
