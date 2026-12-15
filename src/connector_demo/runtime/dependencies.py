import base64
import binascii
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
import zipfile
from email.parser import BytesParser
from pathlib import Path, PurePosixPath


class DependencyError(RuntimeError):
    def __init__(self, message, log=""):
        super().__init__(message)
        self.log = log


class DependencyManager:
    def __init__(self, workspace, *, max_package_bytes=20 * 1024 * 1024, timeout_seconds=120):
        self.directory = Path(workspace).resolve() / "dependencies"
        self.max_package_bytes = max_package_bytes
        self.timeout_seconds = timeout_seconds

    @staticmethod
    def _name(filename):
        if (not isinstance(filename, str) or len(filename) > 240
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", filename)
                or not filename.endswith((".whl", ".tar.gz"))):
            raise DependencyError("依赖包文件名无效，请上传 .whl 或 .tar.gz Python 安装包。")
        return filename

    @staticmethod
    def _distribution(filename, content):
        if filename.endswith(".whl"):
            import io

            try:
                with zipfile.ZipFile(io.BytesIO(content)) as archive:
                    for item in archive.infolist():
                        path = PurePosixPath(item.filename)
                        if path.is_absolute() or ".." in path.parts or "\\" in item.filename:
                            raise DependencyError("依赖包包含无效的文件路径。")
                    metadata = [item for item in archive.infolist() if item.filename.endswith(".dist-info/METADATA")]
                    if len(metadata) != 1 or metadata[0].file_size > 256 * 1024:
                        raise DependencyError("Wheel 缺少有效的包元数据。")
                    message = BytesParser().parsebytes(archive.read(metadata[0]))
                    name = message.get("Name")
                    if not name or not message.get("Version"):
                        raise DependencyError("Wheel 缺少包名或版本。")
                    return re.sub(r"[-_.]+", "-", name).lower()
            except (zipfile.BadZipFile, KeyError, OSError) as error:
                raise DependencyError("无法读取 Wheel 安装包。") from error
        return re.sub(r"[-_.]+", "-", filename[:-7].rsplit("-", 1)[0]).lower()

    def _upload(self, value):
        if not isinstance(value, dict):
            raise DependencyError("上传依赖需要提供文件名和 Base64 内容。")
        filename = self._name(value.get("filename"))
        encoded = value.get("content_base64")
        if not isinstance(encoded, str) or not encoded:
            raise DependencyError("依赖包内容不能为空。")
        if len(encoded) > ((self.max_package_bytes + 2) // 3) * 4:
            raise DependencyError("单个依赖包不能超过上传大小限制。")
        try:
            content = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as error:
            raise DependencyError("依赖包内容不是有效的 Base64。") from error
        if not content or len(content) > self.max_package_bytes:
            raise DependencyError("依赖包为空或超过上传大小限制。")
        return {"filename": filename, "content": content,
                "distribution": self._distribution(filename, content)}

    @staticmethod
    def _log(path):
        if not path.exists():
            return ""
        with path.open("rb") as handle:
            handle.seek(max(0, path.stat().st_size - 64 * 1024))
            return handle.read().decode("utf-8", errors="replace")

    def build(self, current_manifest=None, uploads=None, remove_filenames=None):
        uploads = [] if uploads is None else uploads
        remove_filenames = [] if remove_filenames is None else remove_filenames
        if not isinstance(uploads, list) or not isinstance(remove_filenames, list):
            raise DependencyError("依赖上传和移除项必须是列表。")
        if len(uploads) > 20:
            raise DependencyError("一次最多上传 20 个依赖包。")
        removed = {self._name(filename) for filename in remove_filenames}
        current_packages = (current_manifest or {}).get("packages", [])
        known = {package["filename"] for package in current_packages}
        if not removed <= known:
            raise DependencyError("要移除的依赖包不存在。")
        prepared = [self._upload(value) for value in uploads]
        if sum(len(value["content"]) for value in prepared) > self.max_package_bytes:
            raise DependencyError("一次上传的依赖包总大小不能超过上传大小限制。")
        distributions = [value["distribution"] for value in prepared]
        if len(set(distributions)) != len(distributions):
            raise DependencyError("同一次上传不能包含同一个 Python 包的多个版本。")
        packages = []
        for package in current_packages:
            filename = self._name(package["filename"])
            if filename in removed:
                continue
            path = Path(package["path"]).resolve()
            if not path.is_relative_to(self.directory.resolve()) or not path.is_file():
                raise DependencyError("已保存的依赖包不存在，请重新上传。")
            content = path.read_bytes()
            if hashlib.sha256(content).hexdigest() != package["sha256"]:
                raise DependencyError("已保存的依赖包内容发生变化，请重新上传。")
            distribution = self._distribution(filename, content)
            if distribution not in distributions:
                packages.append({"filename": filename, "content": content, "distribution": distribution})
        packages.extend(prepared)
        if len(packages) > 20:
            raise DependencyError("每个连接器最多保留 20 个上传包。")
        if not packages:
            return None
        identifier = uuid.uuid4().hex
        environment = self.directory / identifier
        package_directory = environment / "packages"
        package_directory.mkdir(parents=True, mode=0o700)
        log_directory = self.directory / "build-logs"
        log_directory.mkdir(exist_ok=True)
        log_path = log_directory / (identifier + ".log")
        python = environment / "venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        manifest_packages = []
        started = time.monotonic()

        def run(arguments, log_file, capture=False):
            remaining = self.timeout_seconds - (time.monotonic() - started)
            if remaining <= 0:
                raise subprocess.TimeoutExpired(arguments, self.timeout_seconds)
            process_environment = os.environ.copy()
            for key in ("PYTHONPATH", "PYTHONHOME"):
                process_environment.pop(key, None)
            process_environment["PYTHONNOUSERSITE"] = "1"
            result = subprocess.run(
                arguments, cwd=environment, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE if capture else log_file,
                stderr=log_file, timeout=remaining, check=False, env=process_environment,
            )
            if result.returncode:
                raise DependencyError("Python 依赖安装失败，请查看安装日志。")
            return result.stdout

        try:
            for package in packages:
                path = package_directory / package["filename"]
                path.write_bytes(package["content"])
                path.chmod(0o600)
                manifest_packages.append({"filename": package["filename"], "size": len(package["content"]),
                                          "sha256": hashlib.sha256(package["content"]).hexdigest(),
                                          "path": str(path)})
            with log_path.open("wb") as log_file:
                log_path.chmod(0o600)
                run([sys.executable, "-m", "venv", str(environment / "venv")], log_file)
                install_command = [str(python), "-m", "pip", "--isolated", "--disable-pip-version-check",
                                   "install", "--no-index", "--find-links", str(package_directory),
                                   "--no-input", "--no-compile", "--no-warn-script-location", "--no-build-isolation"]
                build_tools = [package["path"] for package in manifest_packages
                               if self._distribution(package["filename"], Path(package["path"]).read_bytes())
                               in {"setuptools", "wheel"} and package["filename"].endswith(".whl")]
                if build_tools:
                    run([*install_command, "--no-deps", *build_tools], log_file)
                run([*install_command, *[package["path"] for package in manifest_packages]], log_file)
                inventory = run([str(python), "-I", "-c",
                                 "import importlib.metadata,json,sys; "
                                 "print(json.dumps({'python_version':sys.version.split()[0],"
                                 "'installed':[{'name':d.metadata['Name'],'version':d.version} "
                                 "for d in importlib.metadata.distributions()]}))"], log_file, capture=True)
            discovered = json.loads(inventory)
            return {"id": identifier, "python_executable": str(python),
                    "python_version": discovered["python_version"], "packages": manifest_packages,
                    "installed": sorted(discovered["installed"], key=lambda package: package["name"].lower()),
                    "log": self._log(log_path)}
        except (DependencyError, OSError, subprocess.TimeoutExpired, ValueError) as error:
            log = self._log(log_path)
            shutil.rmtree(environment, ignore_errors=True)
            if isinstance(error, subprocess.TimeoutExpired):
                message = f"Python 依赖构建超过 {self.timeout_seconds} 秒，已停止。"
            elif isinstance(error, DependencyError):
                message = str(error)
            else:
                message = "Python 依赖环境构建失败：" + str(error)
            raise DependencyError(message, log=log) from error
