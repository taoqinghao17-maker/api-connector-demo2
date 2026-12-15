"""Build a tiny, installable vendor SDK wheel using only the standard library."""

import base64
import csv
import hashlib
import io
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


ROOT = Path(__file__).resolve().parents[1]
VERSION = "1.0.0"
WHEEL_NAME = f"vendor_project_sdk-{VERSION}-py3-none-any.whl"
PACKAGE_SOURCE = '''"""Example vendor SDK: authenticate and fetch the local project API."""

import json
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen


__version__ = "1.0.0"


class Client:
    def __init__(self, base_url, api_token):
        self.base_url = base_url.rstrip("/")
        parsed = urlsplit(self.base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("base_url must be an HTTP or HTTPS URL")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("base_url cannot contain credentials or query parameters")
        if not isinstance(api_token, str) or not api_token:
            raise ValueError("api_token must be a nonempty string")
        self.api_token = api_token

    def projects(self):
        """Yield all projects, performing Bearer authentication and pagination."""
        page = 1
        while True:
            query = urlencode({"page": page, "per_page": 2})
            request = Request(
                self.base_url + "/projects?" + query,
                headers={"Authorization": "Bearer " + self.api_token,
                         "Accept": "application/json"},
            )
            with urlopen(request, timeout=10) as response:
                payload = json.load(response)
            if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
                raise ValueError("Project API response must contain a data array")
            for project in payload["data"]:
                if not isinstance(project, dict):
                    raise ValueError("Project API records must be objects")
                yield project
            next_page = payload.get("next_page")
            if next_page is None:
                return
            if type(next_page) is not int or next_page <= page:
                raise ValueError("Project API pagination did not advance")
            page = next_page
'''


def build_wheel(output_directory: Path) -> Path:
    """Return the generated wheel path; no build tools or network are required."""
    output_directory = Path(output_directory)
    output_directory.mkdir(parents=True, exist_ok=True)
    dist_info = f"vendor_project_sdk-{VERSION}.dist-info"
    files = {
        "vendor_project_sdk/__init__.py": PACKAGE_SOURCE.encode("utf-8"),
        f"{dist_info}/METADATA": (
            "Metadata-Version: 2.1\n"
            "Name: vendor-project-sdk\n"
            f"Version: {VERSION}\n"
            "Summary: Local project API vendor SDK example\n"
            "Requires-Python: >=3.10\n\n"
        ).encode("utf-8"),
        f"{dist_info}/WHEEL": (
            "Wheel-Version: 1.0\n"
            "Generator: connector-demo-standard-library\n"
            "Root-Is-Purelib: true\n"
            "Tag: py3-none-any\n"
        ).encode("utf-8"),
    }
    record = io.StringIO(newline="")
    writer = csv.writer(record, lineterminator="\n")
    for filename, content in files.items():
        digest = base64.urlsafe_b64encode(hashlib.sha256(content).digest()).rstrip(b"=").decode("ascii")
        writer.writerow([filename, "sha256=" + digest, len(content)])
    writer.writerow([f"{dist_info}/RECORD", "", ""])
    files[f"{dist_info}/RECORD"] = record.getvalue().encode("utf-8")
    path = output_directory / WHEEL_NAME
    with ZipFile(path, "w", compression=ZIP_DEFLATED) as archive:
        for filename, content in files.items():
            info = ZipInfo(filename, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, content)
    return path


def main():
    path = build_wheel(ROOT / ".local" / "vendor-sdk-example")
    print(path)
    print("在连接器的 Python 依赖页上传此文件，代码参考 examples/vendor_sdk_connector.py。")


if __name__ == "__main__":
    main()
