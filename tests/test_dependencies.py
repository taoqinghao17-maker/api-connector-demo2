import base64
import io
import json
import sqlite3
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

from connector_demo.runtime.dependencies import DependencyError, DependencyManager
from connector_demo.runtime.executor import ExecutionError, discover, load_job, run_sync


def wheel_upload(name="demo_vendor_sdk", version="1.0.0", requirements=()):
    filename = f"{name}-{version}-py3-none-any.whl"
    output = io.BytesIO()
    metadata = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
    metadata += "".join(f"Requires-Dist: {requirement}\n" for requirement in requirements)
    distribution = f"{name}-{version}.dist-info"
    files = {
        f"{name}/__init__.py": f'VERSION = "{version}"\n',
        f"{distribution}/METADATA": metadata,
        f"{distribution}/WHEEL": "Wheel-Version: 1.0\nGenerator: demo-tests\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    files[f"{distribution}/RECORD"] = "".join(f"{path},,\n" for path in [*files, f"{distribution}/RECORD"])
    with zipfile.ZipFile(output, "w") as archive:
        for path, content in files.items():
            archive.writestr(path, content)
    return {"filename": filename, "content_base64": base64.b64encode(output.getvalue()).decode("ascii")}


class DependencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory(prefix="connector-dependencies-")
        cls.directory = Path(cls.temporary.name)
        cls.manager = DependencyManager(cls.directory / "source-a")
        cls.first = cls.manager.build(uploads=[wheel_upload()])
        cls.second = cls.manager.build(cls.first, uploads=[wheel_upload(version="2.0.0")])

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    def version(self, manifest):
        return subprocess.check_output(
            [manifest["python_executable"], "-I", "-c", "import demo_vendor_sdk; print(demo_vendor_sdk.VERSION)"],
            text=True,
        ).strip()

    def test_uploaded_wheel_environment_is_immutable_and_versions_are_isolated(self):
        self.assertEqual(self.version(self.first), "1.0.0")
        self.assertEqual(self.version(self.second), "2.0.0")
        self.assertNotEqual(self.first["python_executable"], self.second["python_executable"])
        self.assertEqual([item["filename"] for item in self.second["packages"]], ["demo_vendor_sdk-2.0.0-py3-none-any.whl"])
        self.assertIn({"name": "demo_vendor_sdk", "version": "1.0.0"}, self.first["installed"])

    def test_installed_sdk_is_used_for_discovery_and_real_sqlite_sync(self):
        directory = self.directory / "execution"
        directory.mkdir(exist_ok=True)
        connector = directory / "connector.py"
        connector.write_text(
            "from demo_vendor_sdk import VERSION\n"
            "from connector_demo.sdk import Source,Table\n"
            "def read_items(ctx):\n"
            "    ctx.emit(table='items',record={'id':'1','sdk_version':VERSION})\n"
            "source=Source(name='Vendor SDK', tables=[Table(name='items',schema={'id':'STRING',"
            "'sdk_version':'STRING'},primary_key=['id'],sync_type='full_refresh',read=read_items)])\n",
            encoding="utf-8",
        )
        configuration = directory / "configuration.json"
        configuration.write_text("{}", encoding="utf-8")
        with self.assertRaises(ExecutionError):
            discover(connector, configuration)
        schemas = discover(connector, configuration, python_executable=self.first["python_executable"])
        self.assertEqual(schemas[0]["table"], "items")
        job_path = directory / "job.json"
        job_path.write_text(json.dumps({
            "sync_id": "vendor-sdk", "connector": "connector.py", "configuration": "configuration.json",
            "selected_tables": ["items"], "destination": {"type": "sqlite", "path": "target.db"},
            "runtime": {"state_path": "runtime.db", "log_dir": "logs", "timeout_seconds": 10,
                        "python_executable": self.first["python_executable"]},
        }), encoding="utf-8")
        summary = run_sync(load_job(job_path))
        self.assertEqual(summary["status"], "succeeded")
        with sqlite3.connect(directory / "target.db") as connection:
            self.assertEqual(connection.execute("SELECT sdk_version FROM items").fetchall(), [("1.0.0",)])

    def test_failed_install_does_not_change_existing_environment(self):
        failed = wheel_upload("missing_sdk", requirements=["nonexistent_vendor_dependency_xyz==999.0.0"])
        with self.assertRaises(DependencyError) as caught:
            self.manager.build(self.first, uploads=[failed])
        self.assertIn("nonexistent_vendor_dependency_xyz", caught.exception.log)
        self.assertEqual(self.version(self.first), "1.0.0")
        environments = [path for path in self.manager.directory.iterdir() if path.name != "build-logs"]
        self.assertEqual(len(environments), 2)

    def test_invalid_uploads_are_rejected_before_environment_creation(self):
        for filename, content in [("../package.whl", "eA=="), ("package.jar", "eA=="),
                                  ("package.whl", "%%%"), ("package.whl", "eA==")]:
            with self.subTest(filename=filename, content=content), self.assertRaises(DependencyError):
                self.manager.build(uploads=[{"filename": filename, "content_base64": content}])
        limited = DependencyManager(self.directory / "small", max_package_bytes=3)
        with self.assertRaises(DependencyError):
            limited.build(uploads=[wheel_upload()])
        first = wheel_upload("first_vendor")
        second = wheel_upload("other_vendor")
        total_limit = max(len(base64.b64decode(value["content_base64"])) for value in [first, second])
        limited = DependencyManager(self.directory / "total-limit", max_package_bytes=total_limit)
        with self.assertRaisesRegex(DependencyError, "总大小"):
            limited.build(uploads=[first, second])

    def test_remove_last_package_returns_default_environment_without_deleting_old(self):
        self.assertIsNone(self.manager.build(self.first, remove_filenames=[self.first["packages"][0]["filename"]]))
        self.assertEqual(self.version(self.first), "1.0.0")

    def test_multiple_uploaded_wheels_resolve_dependencies_offline(self):
        manager = DependencyManager(self.directory / "source-b")
        manifest = manager.build(uploads=[wheel_upload("vendor_shared"),
                                          wheel_upload("vendor_client", requirements=["vendor_shared==1.0.0"])])
        installed = {item["name"]: item["version"] for item in manifest["installed"]}
        self.assertEqual(installed["vendor_shared"], "1.0.0")
        self.assertEqual(installed["vendor_client"], "1.0.0")


if __name__ == "__main__":
    unittest.main()
