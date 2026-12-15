import argparse
import json
import sys
import traceback
from pathlib import Path

from connector_demo.destinations.sqlite import SQLiteDestination
from connector_demo.sdk.messages import decode_message, encode_message


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True)
    args = parser.parse_args(argv)
    destination = None
    completed = False
    pending_acknowledgements = []

    def emit(message):
        sys.stdout.write(encode_message(message) + "\n")
        sys.stdout.flush()

    try:
        payload = json.loads(Path(args.input).read_text(encoding="utf-8"))
        reported = 0

        def report_progress():
            nonlocal reported
            if payload.get("report_progress") and destination.records_written > reported:
                reported = destination.records_written
                emit({"type": "PROGRESS", "records": reported})

        for line in sys.stdin:
            message = decode_message(line)
            kind = message["type"]
            if completed:
                raise ValueError("Received a message after COMPLETE")
            if kind == "SCHEMA":
                if destination is not None:
                    raise ValueError("Received more than one SCHEMA")
                destination = SQLiteDestination(
                    payload["path"], message["tables"], payload["selected_tables"],
                    batch_size=payload.get("batch_size", 100),
                )
            elif destination is None:
                raise ValueError("SCHEMA must be the first writer message")
            elif kind == "UPSERT":
                destination.upsert(message["table"], message["data"])
                report_progress()
            elif kind == "RECORD_SET":
                destination.write_record_set(message)
                report_progress()
            elif kind == "CHECKPOINT":
                if "checkpoint_id" not in message:
                    raise ValueError("Executor must assign a checkpoint_id")
                destination.commit()
                report_progress()
                acknowledgement = {
                    "type": "ACK", "checkpoint_id": message["checkpoint_id"],
                    "records": destination.records_processed,
                }
                if destination.has_full_refresh:
                    pending_acknowledgements.append(acknowledgement)
                else:
                    emit(acknowledgement)
            elif kind == "COMPLETE":
                destination.finish()
                report_progress()
                for acknowledgement in pending_acknowledgements:
                    emit(acknowledgement)
                completed = True
                emit({"type": "COMPLETE"})
            else:
                raise ValueError(f"Unexpected writer message: {kind}")
        if not completed:
            raise ValueError("Writer input ended without successful COMPLETE")
        return 0
    except Exception as error:
        if destination is not None:
            destination.rollback()
        traceback.print_exc(file=sys.stderr)
        try:
            emit({"type": "ERROR", "message": f"{type(error).__name__}: {error}"})
        except (BrokenPipeError, OSError):
            pass
        return 1
    finally:
        if destination is not None:
            destination.close()


if __name__ == "__main__":
    raise SystemExit(main())
