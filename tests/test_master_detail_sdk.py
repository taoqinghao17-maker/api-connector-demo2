import copy
import unittest

from connector_demo.runtime.source_runner import execute_source
from connector_demo.sdk import ProtocolError, Source, Table, resolve_catalog
from connector_demo.sdk.messages import decode_message, encode_message, message_record_count, validate_record_set


def no_read(ctx):
    pass


def order_source(read=no_read, *, children=True, incremental=True):
    tables = [Table(
        name="orders", schema={"id": "STRING", "updated_at": "INTEGER", "total": "DOUBLE"},
        primary_key=["id"], read=read,
        sync_type="incremental" if incremental else "full_refresh",
        incremental={"cursor_field": "updated_at", "cursor_type": "NUMERIC", "start_position": 0} if incremental else None,
    )]
    if children:
        tables.extend([
            Table(name="items", schema={"order_id": "STRING", "line_id": "STRING", "quantity": "INTEGER"},
                  primary_key=["order_id", "line_id"], parent="orders", array_path=["items"], parent_key={"order_id": "id"}),
            Table(name="payments", schema={"order_id": "STRING", "amount": "DOUBLE"}, primary_key=[],
                  parent="orders", array_path=["payments"], parent_key={"order_id": "id"}),
        ])
    return Source(name="orders", tables=tables)


def order():
    return {"id": "O1", "updated_at": 1, "total": 3.0,
            "items": [{"line_id": "L1", "quantity": 2}], "payments": [{"amount": 3.0}]}


class MasterDetailSDKTests(unittest.TestCase):
    def test_catalog_declares_inheritance_field_roles_and_json_shape(self):
        catalog = order_source().schema()
        root, items, payments = catalog
        self.assertEqual(root["table_role"], "MAIN")
        self.assertEqual(root["json_columns"]["items"], "JSON")
        self.assertNotIn("items", root["columns"])
        self.assertEqual(items["root_table"], "orders")
        self.assertEqual(items["sync_type"], "incremental")
        self.assertEqual(items["incremental"], root["incremental"])
        self.assertEqual(items["field_roles"]["order_id"], "MAIN_TABLE_KEY")
        self.assertEqual(items["field_roles"]["line_id"], "SUB_TABLE_KEY")
        self.assertEqual(payments["primary_key"], [])

    def test_child_selection_adds_parent_reads_once_and_keeps_only_selected_collection(self):
        seen = []
        messages = []

        def read(ctx):
            seen.append(ctx.selected_tables)
            ctx.emit_nested(table="orders", record=order())

        source = order_source(read)
        execute_source(source, {}, ["items"], {}, messages.append)
        self.assertEqual(seen, [frozenset({"orders", "items"})])
        self.assertEqual(messages[0]["data"], {"id": "O1", "updated_at": 1, "total": 3.0})
        self.assertEqual(set(messages[0]["children"]), {"items"})
        self.assertEqual(messages[0]["children"]["items"]["records"][0]["order_id"], "O1")
        self.assertEqual(message_record_count(messages[0]), 2)
        validate_record_set(decode_message(encode_message(messages[0])), source.schema(), ["orders", "items"])

    def test_sibling_arrays_are_separate_and_empty_collection_is_preserved(self):
        messages = []
        record = order()
        record["items"] = []

        def read(ctx):
            ctx.emit_nested(table="orders", record=record)

        source = order_source(read)
        execute_source(source, {}, ["orders", "items", "payments"], {}, messages.append)
        self.assertEqual(messages[0]["children"]["items"], {"parent_values": {"order_id": "O1"}, "records": []})
        self.assertEqual(len(messages[0]["children"]["payments"]["records"]), 1)
        self.assertEqual(message_record_count(messages[0]), 2)
        self.assertEqual(record["payments"], [{"amount": 3.0}])

    def test_invalid_child_prevents_entire_packet_output(self):
        invalids = []
        for value in (None, {}, "not an array"):
            record = order()
            record["items"] = value
            invalids.append(record)
        record = order()
        del record["items"]
        invalids.append(record)
        for item in ({"line_id": "L1", "quantity": "bad"},
                     {"line_id": "L1", "quantity": 1, "order_id": "another"}):
            record = order()
            record["items"] = [item]
            invalids.append(record)
        record = order()
        record["items"] *= 2
        invalids.append(record)
        for invalid in invalids:
            messages = []

            def read(ctx):
                ctx.emit_nested(table="orders", record=invalid)

            with self.subTest(record=invalid), self.assertRaises(ProtocolError):
                execute_source(order_source(read), {}, ["orders", "items"], {}, messages.append)
            self.assertEqual(messages, [])

    def test_plain_emit_cannot_bypass_master_detail_packet(self):
        for name in ("orders", "items"):
            def read(ctx):
                ctx.emit(table=name, record={"id": "O1"})

            with self.subTest(table=name), self.assertRaisesRegex(ProtocolError, "emit_nested"):
                execute_source(order_source(read), {}, ["orders", "items"], {}, lambda message: None)

    def test_json_mode_preserves_raw_arrays_without_injected_keys(self):
        messages = []
        record = order()

        def read(ctx):
            ctx.emit_nested(table="orders", record=record)

        source = order_source(read)
        catalog = source.schema(output_modes={"orders": "AS_JSON"})
        self.assertEqual([table["table"] for table in catalog], ["orders"])
        execute_source(source, {}, ["orders"], {}, messages.append, output_modes={"orders": "AS_JSON"})
        self.assertEqual(messages, [{"type": "UPSERT", "table": "orders", "data": record}])
        self.assertNotIn("order_id", messages[0]["data"]["items"][0])
        with self.assertRaises(ProtocolError):
            execute_source(source, {}, ["items"], {}, lambda message: None, output_modes={"orders": "AS_JSON"})
        self.assertEqual(resolve_catalog(source.schema(), {"orders": "AS_JSON"}), catalog)

    def test_nested_paths_remove_only_declared_arrays_and_preserve_json_mode(self):
        record = {"id": "O1", "details": {"items": [{"quantity": 2}], "payments": [{"amount": 3.0}]}}
        messages = []

        def read(ctx):
            ctx.emit_nested(table="orders", record=record)

        source = Source(name="nested", tables=[
            Table(name="orders", schema={"id": "STRING"}, primary_key=["id"], sync_type="full_refresh", read=read),
            Table(name="items", schema={"order_id": "STRING", "quantity": "INTEGER"}, primary_key=[],
                  parent="orders", array_path=["details", "items"], parent_key={"order_id": "id"}),
            Table(name="payments", schema={"order_id": "STRING", "amount": "DOUBLE"}, primary_key=[],
                  parent="orders", array_path=["details", "payments"], parent_key={"order_id": "id"}),
        ])
        execute_source(source, {}, ["orders", "items"], {}, messages.append)
        self.assertEqual(messages[0]["data"], {"id": "O1"})
        self.assertEqual(messages[0]["raw_data"], record)
        self.assertEqual(messages[0]["children"]["items"]["records"], [{"order_id": "O1", "quantity": 2}])
        messages.clear()
        execute_source(source, {}, ["orders"], {}, messages.append, output_modes={"orders": "AS_JSON"})
        self.assertEqual(messages, [{"type": "UPSERT", "table": "orders", "data": record}])

    def test_json_mode_still_rejects_invalid_child_data_and_conflicting_parent_keys(self):
        for invalid in ({"quantity": "bad", "line_id": "L1"},
                        {"quantity": 1, "line_id": "L1", "order_id": "wrong"}):
            messages = []
            record = order()
            record["items"] = [invalid]

            def read(ctx):
                ctx.emit_nested(table="orders", record=record)

            with self.subTest(record=invalid), self.assertRaises(ProtocolError):
                execute_source(order_source(read), {}, ["orders"], {}, messages.append,
                               output_modes={"orders": "AS_JSON"})
            self.assertEqual(messages, [])

    def test_invalid_output_modes_and_initial_positions_fail_before_read(self):
        calls = []
        source = order_source(lambda ctx: calls.append(True))
        for modes in ([], {"orders": {}}, {"orders": "other"}, {"items": "AS_JSON"}, {"missing": "AS_JSON"}):
            with self.subTest(modes=modes), self.assertRaises(ProtocolError):
                source.schema(output_modes=modes)
        for positions in ([], {"missing": 1}, {"items": 1}, {"orders": "not numeric"}, {"orders": True}):
            with self.subTest(positions=positions), self.assertRaises(ProtocolError):
                execute_source(source, {}, ["orders"], {}, lambda message: None, initial_positions=positions)
        self.assertEqual(calls, [])

    def test_timestamp_cursor_orders_instants_and_rejects_naive_datetime(self):
        messages = []
        seen = []

        def read(ctx):
            seen.append(ctx.cursor)
            ctx.checkpoint_cursor("2026-12-08T01:00:00Z")

        source = Source(name="timestamps", tables=[Table(
            name="events", schema={"id": "STRING", "updated_at": "STRING"}, primary_key=["id"],
            sync_type="incremental", read=read,
            incremental={"cursor_field": "updated_at", "cursor_type": "TIMESTAMP", "start_position": "2026-12-08T08:00:00+08:00"},
        )])
        execute_source(source, {}, ["events"], {}, messages.append)
        self.assertEqual(seen, ["2026-12-08T08:00:00+08:00"])
        self.assertEqual(next(iter(messages[0]["state"]["_read_states"].values()))["cursor"], "2026-12-08T01:00:00Z")
        with self.assertRaises(ProtocolError):
            execute_source(source, {}, ["events"], {}, messages.append, initial_positions={"events": "2026-12-08T01:00:00"})

    def test_cursor_initial_position_override_state_and_monotonicity(self):
        seen = []
        messages = []

        def read(ctx):
            seen.append(ctx.cursor)
            ctx.checkpoint_cursor(ctx.cursor + 1)

        source = order_source(read)
        execute_source(source, {}, ["orders", "items"], {}, messages.append, initial_positions={"orders": 20})
        state = messages[-1]["state"]
        execute_source(source, {}, ["orders", "items"], state, messages.append, initial_positions={"orders": 99})
        execute_source(source, {}, ["orders", "items", "payments"], state, messages.append)
        self.assertEqual(seen, [20, 21, 0])

        def backwards(ctx):
            ctx.checkpoint_cursor(ctx.cursor - 1)

        with self.assertRaisesRegex(ProtocolError, "backwards"):
            execute_source(order_source(backwards), {}, ["orders"], {}, lambda message: None)

        def mutate_state(ctx):
            ctx.state["cursor"] = -5
            ctx.checkpoint_cursor(-1)

        with self.assertRaisesRegex(ProtocolError, "backwards"):
            execute_source(order_source(mutate_state), {}, ["orders"], {}, lambda message: None)

    def test_invalid_relationships_and_cursor_declarations_fail_during_discovery(self):
        root, child, payments = order_source().tables
        variants = [
            {"parent": "missing"}, {"parent_key": {"order_id": "updated_at"}},
            {"array_path": []}, {"collection_mode": "append"}, {"sync_type": "full_refresh"},
            {"array_path": [1]}, {"parent_key": []}, {"parent_key": {"order_id": []}},
            {"read": lambda ctx: None},
        ]
        for override in variants:
            values = {"name": "items", "schema": child.schema, "primary_key": child.primary_key,
                      "parent": child.parent, "array_path": child.array_path, "parent_key": child.parent_key}
            with self.subTest(override=override), self.assertRaises(ProtocolError):
                Source(name="bad", tables=[root, Table(**{**values, **override})])
        with self.assertRaises(ProtocolError):
            Table(name="bad", schema={"id": "STRING"}, primary_key=["id"], read=no_read, sync_type="incremental",
                  incremental={"cursor_field": "missing", "cursor_type": "NUMERIC", "start_position": 0})
        with self.assertRaises(ProtocolError):
            Source(name="deep", tables=[root, child, Table(
                name="nested", schema={"line_id": "STRING"}, primary_key=[], parent="items", array_path=["nested"],
                parent_key={"line_id": "line_id"},
            )])

    def test_wire_packet_relationship_tampering_is_rejected(self):
        messages = []

        def read(ctx):
            ctx.emit_nested(table="orders", record=order())

        source = order_source(read)
        execute_source(source, {}, ["orders", "items"], {}, messages.append)
        for change in ("missing_collection", "wrong_parent", "wrong_child"):
            message = copy.deepcopy(messages[0])
            if change == "missing_collection":
                message["children"].clear()
            elif change == "wrong_parent":
                message["children"]["items"]["parent_values"]["order_id"] = "wrong"
            else:
                message["children"]["items"]["records"][0]["order_id"] = "wrong"
            with self.subTest(change=change), self.assertRaises(ProtocolError):
                validate_record_set(message, source.schema(), ["orders", "items"])

    def test_legacy_incremental_is_explicitly_marked_custom_state(self):
        source = Source(name="legacy", tables=[Table(name="events", schema={"value": "STRING"},
                        primary_key=[], allow_replay=True, sync_type="incremental", read=no_read)])
        definition = source.schema()[0]
        self.assertEqual(definition["write_mode"], "append")
        self.assertEqual(definition["state_mode"], "custom_state")
        self.assertTrue(definition["warnings"])

    def test_master_detail_and_ordinary_table_share_one_read_and_standard_cursor(self):
        calls = []
        messages = []

        def read(ctx):
            calls.append(ctx.selected_tables)
            if "orders" in ctx.selected_tables:
                self.assertEqual(ctx.cursor, 0)
                ctx.emit_nested(table="orders", record=order())
            if "customers" in ctx.selected_tables:
                ctx.emit(table="customers", record={"id": "C1"})
            if "orders" in ctx.selected_tables:
                ctx.checkpoint_cursor(1)

        source = Source(name="shared", tables=[
            *order_source(read).tables,
            Table(name="customers", schema={"id": "STRING"}, primary_key=["id"],
                  sync_type="full_refresh", read=read),
        ])
        execute_source(source, {}, ["items", "customers"], {}, messages.append)
        self.assertEqual(calls, [frozenset({"orders", "items", "customers"})])
        self.assertEqual([message["type"] for message in messages], ["RECORD_SET", "UPSERT", "CHECKPOINT"])
        self.assertEqual(messages[0]["table"], "orders")
        self.assertEqual(set(messages[0]["children"]), {"items"})
        self.assertEqual(messages[1]["table"], "customers")
        self.assertEqual(len(messages[-1]["state"]["_read_states"]), 1)
        calls.clear()
        messages.clear()
        execute_source(source, {}, ["customers"], {}, messages.append)
        self.assertEqual(calls, [frozenset({"customers"})])
        self.assertEqual(messages, [{"type": "UPSERT", "table": "customers", "data": {"id": "C1"}}])

    def test_two_full_refresh_master_detail_roots_share_one_read_and_filter_outputs(self):
        calls = []
        messages = []

        def read(ctx):
            calls.append(ctx.selected_tables)
            if "orders" in ctx.selected_tables:
                ctx.emit_nested(table="orders", record=order())
            if "shipments" in ctx.selected_tables:
                ctx.emit_nested(table="shipments", record={"id": "S1", "events": [{"status": "delivered"}]})

        source = Source(name="two_roots", tables=[
            *order_source(read, incremental=False).tables,
            Table(name="shipments", schema={"id": "STRING"}, primary_key=["id"],
                  sync_type="full_refresh", read=read),
            Table(name="shipment_events", schema={"shipment_id": "STRING", "status": "STRING"}, primary_key=[],
                  parent="shipments", array_path=["events"], parent_key={"shipment_id": "id"}),
        ])
        execute_source(source, {}, ["items", "shipment_events"], {}, messages.append)
        self.assertEqual(calls, [frozenset({"orders", "items", "shipments", "shipment_events"})])
        self.assertEqual([message["table"] for message in messages], ["orders", "shipments"])
        self.assertEqual(messages[1]["children"]["shipment_events"]["records"],
                         [{"shipment_id": "S1", "status": "delivered"}])
        calls.clear()
        messages.clear()
        execute_source(source, {}, ["shipment_events"], {}, messages.append)
        self.assertEqual(calls, [frozenset({"shipments", "shipment_events"})])
        self.assertEqual([message["table"] for message in messages], ["shipments"])

    def test_shared_standard_incremental_roots_report_cursor_ambiguity(self):
        def read(ctx):
            current = ctx.cursor

        source = Source(name="ambiguous", tables=[
            Table(name=name, schema={"id": "STRING", "revision": "INTEGER"}, primary_key=["id"],
                  sync_type="incremental", read=read,
                  incremental={"cursor_field": "revision", "cursor_type": "NUMERIC", "start_position": 0})
            for name in ("orders", "customers")
        ])
        with self.assertRaisesRegex(ProtocolError, "exactly one selected root"):
            execute_source(source, {}, ["orders", "customers"], {}, lambda message: None)


if __name__ == "__main__":
    unittest.main()
