import argparse
import contextlib
import importlib.util
import json
import logging
import os
import sys
import traceback
from pathlib import Path

from connector_demo.sdk import Connector, Source
from connector_demo.sdk.messages import encode_message, validate_schema
from connector_demo.sdk.operations import operation_context

from .source_runner import execute_source, sampled_output


def load_connector(path):
    path = Path(path).resolve()
    if not path.is_file():
        raise ValueError(f"Connector file does not exist: {path}")
    sys.path.insert(0, str(path.parent))
    spec = importlib.util.spec_from_file_location("user_connector", str(path))
    if spec is None or spec.loader is None:
        raise ValueError("Unable to load connector module")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    connector = getattr(module, "source", None)
    if connector is None:
        connector = getattr(module, "connector", None)
    if not isinstance(connector, (Source, Connector)):
        raise ValueError("connector.py must export source = Source(..., readers=[HttpReader instances])")
    return connector


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True)
    args = parser.parse_args(argv)
    sys.stdout.flush()
    protocol_output = os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8", buffering=1)
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(levelname)s %(message)s")

    def emit(message):
        protocol_output.write(encode_message(message) + "\n")
        protocol_output.flush()

    try:
        payload = json.loads(Path(args.input).read_text(encoding="utf-8"))
        from .ai_probe_worker import install_probe_guards, set_probe_resource_limits
        set_probe_resource_limits(payload.get("timeout_seconds", 35))
        if payload.get("execution_policy") is not None:
            install_probe_guards(payload["execution_policy"].get("allowed_origins", []), Path(args.input).parent,
                                 readable_paths=(payload["connector"],),
                                 readable_roots=(Path(__file__).resolve().parents[2],))
        with contextlib.redirect_stdout(sys.stderr):
            connector = load_connector(payload["connector"])
            if payload.get("operation") == "parameters":
                parameters = {}
                if isinstance(connector, Source):
                    for name, definition in connector.parameters.items():
                        parameters[name] = {
                            key: value for key, value in definition.items()
                            if key in {"label", "type", "required", "description", "default"}
                            and not (key == "default" and definition.get("type") == "secret")
                        }
                emit({"type": "COMPLETE", "parameters": parameters})
                return 0
            tables = validate_schema(
                connector.schema(payload["configuration"], output_modes=payload.get("output_modes"))
                if isinstance(connector, Source) else connector.schema(payload["configuration"])
            )
            emit({"type": "SCHEMA", "tables": tables})
            sampled = set()
            sample_limit = payload.get("sample_limit") if payload.get("operation") == "debug" else None
            if payload.get("operation", "sync") in {"sync", "debug"}:
                selected = ([table["table"] for table in tables] if payload.get("operation") == "debug"
                            else payload["selected_tables"])
                known = {table["table"] for table in tables}
                if not selected or len(selected) != len(set(selected)) or not set(selected) <= known:
                    raise ValueError("selected_tables must contain unique declared table names")
                if isinstance(connector, Source):
                    execute_source(
                        connector, payload["configuration"], selected,
                        {} if payload.get("operation") == "debug" else payload.get("state", {}), emit,
                        initial_positions=payload.get("initial_positions", {}),
                        output_modes=payload.get("output_modes"), sample_limit=sample_limit, sampled=sampled,
                    )
                else:
                    with sampled_output(emit, selected, sample_limit, sampled) as output, operation_context(output, selected):
                        result = connector.update(payload["configuration"], payload.get("state", {}))
                        if result is not None:
                            raise ValueError("update() must return None; submit data with Operations")
            emit({"type": "COMPLETE", **({"sampled_tables": sorted(sampled)} if sampled else {})})
        return 0
    except Exception as error:
        traceback.print_exc(file=sys.stderr)
        try:
            emit({"type": "ERROR", "message": f"{type(error).__name__}: {error}"})
        except (BrokenPipeError, OSError):
            pass
        return 1
    finally:
        protocol_output.close()


if __name__ == "__main__":
    raise SystemExit(main())
