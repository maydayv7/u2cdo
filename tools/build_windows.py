"""Assemble the private Windows x64 bundle on either host"""

import hashlib
import json
import shutil
import tempfile
from http.client import HTTPResponse
from pathlib import Path
from typing import cast
from urllib.request import urlopen
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
PYTHON = "python-3.14.10-embed-amd64.zip"
PYTHON_SHA = "90905e64a840557d8c1bc4f5b74db3d7ee85e3ffb217611cac1c7813acea4159"
WHEELS = {
    "winrt_runtime-4.2.1-cp314-cp314-win_amd64.whl": "a098bbf9aa226427213cb65c2271a7973ea6e630acba191cbda5ade48be74caa",
    "hidapi-0.16.0-cp314-cp314-win_amd64.whl": "8daa2c3d6536acaa31b996afa63f024776cf1834b174360fd3aadf521a47e9ab",
    "winrt_windows_storage_streams-4!10.0.28000.3231-py3-none-any.whl": "b6ac387a83520ee3c4f27ee728612c108751fcbeaa1af7cddc75e786ec8fe7c3",
    "winrt_windows_foundation-4!10.0.28000.3231-py3-none-any.whl": "6ea26d3eba0a2ca7652f7aabb86d4d6887506a5ea2daad9c5784ee0359d4097d",
    "winrt_windows_foundation_collections-4!10.0.28000.3231-py3-none-any.whl": "a4bf6ec4f714c7feb00edb2bb3bd04231828eb81ae7a21ae50c19e3ad703f5a7",
    "winrt_windows_devices_bluetooth-4!10.0.28000.3231-py3-none-any.whl": "3903dd91d28b4ff4de68096d9ed32731eb03a653adb6dfef3e174459fcc0b65d",
    "winrt_windows_devices_enumeration-4!10.0.28000.3231-py3-none-any.whl": "f64dcec9575b5607b3b36ed99298493ef60b8b276c24c0a764c6a4eb76333858",
    "typing_extensions-4.16.0-py3-none-any.whl": "481caa481374e813c1b176ada14e97f1f67a4539ce9cfeb3f350d78d6370c2e8",
}


def download(url: str, timeout: int) -> bytes:
    with cast(HTTPResponse, urlopen(url, timeout=timeout)) as response:
        return response.read()


def fetch(name: str, expected: str) -> Path:
    cached = DIST / name
    if not cached.exists():
        if name == PYTHON:
            url = f"https://www.python.org/ftp/python/3.14.10/{name}"
        else:
            package, version, _ = name.split("-", 2)
            info = download(f"https://pypi.org/pypi/{package}/{version}/json", timeout=30)
            release = cast(dict[str, list[dict[str, str]]], json.loads(info))
            url = next(file["url"] for file in release["urls"] if file["filename"] == name)
        data = download(url, timeout=60)
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError(f"Download checksum mismatch for {name}")
        _ = cached.write_bytes(data)
    if hashlib.sha256(cached.read_bytes()).hexdigest() != expected:
        raise ValueError(f"Cache checksum mismatch for {name}")
    return cached


def build() -> None:
    DIST.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        runtime = Path(tmp) / "runtime"
        for name, expected in {PYTHON: PYTHON_SHA, **WHEELS}.items():
            with ZipFile(fetch(name, expected)) as archive:
                archive.extractall(runtime)
        (runtime / "u2cdo").mkdir()
        for module in (ROOT / "u2cdo").glob("*.py"):
            _ = shutil.copy(module, runtime / "u2cdo")
        _ = shutil.copy(ROOT / "README.md", tmp)
        _ = shutil.copy(ROOT / "LICENSE", tmp)
        for source in sorted((ROOT / "firmware").rglob("*")):
            if source.is_file() and (
                source.suffix in (".c", ".h", ".s", ".ld", ".py", ".sha256")
                or source.name == "Makefile"
            ):
                destination = Path(tmp) / source.relative_to(ROOT)
                destination.parent.mkdir(parents=True, exist_ok=True)
                _ = shutil.copy(source, destination)
        _ = (Path(tmp) / "u2cdo.cmd").write_bytes(
            b'@echo off\r\n"%~dp0runtime\\python.exe" -B -m u2cdo %*\r\n'
        )
        output = DIST / "u2cdo-windows-x64.zip"
        with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
            for path in sorted(Path(tmp).rglob("*")):
                if path.is_file():
                    archive.write(path, path.relative_to(tmp))
    print(output)


if __name__ == "__main__":
    build()
