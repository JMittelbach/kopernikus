"""Pinned coding release. Downloads run only in the model worker, never on a catalog scan."""
import hashlib
import io
import os
import platform
import shutil
import tarfile
import tempfile
from pathlib import Path

from . import config
from .qwen4_gguf import MANIFEST

REPO = "JannesMitt/Kopernikus-Qwen4-35B-A3B-Mixed-Q3-GGUF"
REVISION = "ca8eb07e265a95c243b8753f8c44f7b14b20b790"
CONTEXT = 8192
# Homebrew's Ollama 0.40.26, arm64. Verify both the archive and the program.
TAHOE = ("918a53cc5d4908976c8ab6df0710b2ce23812422ced80e3d949203321082cb9e",
         "81aba14b5b7059916018c99e98ce887f7a63cabe14340c35e8323d37145f4f60")
SEQUOIA = ("fdd366cbaad23989fef05fb296f8f5fd76e6805e9d954aaba65207a3750f952e",
           "13f3d853cb5702c45bcb3317e409b54d510df9800116afbf93c65e9076614a48")


def folder():
    return config.HOME / "models" / "qwen4-mixed-q3"


def bottle():
    if platform.system() == "Darwin" and platform.machine() == "arm64":
        major = int(platform.mac_ver()[0].split(".")[0] or 0)
        if major >= 15:
            return TAHOE if major >= 26 else SEQUOIA
    return None


def runtime(install=False):
    pin = bottle()
    if not pin:
        executable = shutil.which("llama-server")
        if not executable:
            raise RuntimeError("Automatic setup requires Apple silicon and macOS 15+. "
                               "On other systems install a compatible llama-server first.")
        return str(Path(executable).resolve())
    archive_sha, binary_sha = pin
    dest = config.HOME / "bin" / "llama-server-qwen4"
    if dest.is_file() and os.access(dest, os.X_OK):
        with dest.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() == binary_sha:
                return str(dest.resolve())
    if not install:
        raise RuntimeError("Missing or damaged Qwen4 runtime. Download the profile again.")
    import requests
    url = "https://ghcr.io/v2/homebrew/core/ollama/blobs/sha256:" + archive_sha
    with requests.get(url, headers={"Authorization": "Bearer QQ=="}, timeout=60, stream=True) as response:
        response.raise_for_status()
        data = response.raw.read(32 * 1024 * 1024)
    if hashlib.sha256(data).hexdigest() != archive_sha:
        raise ValueError("Qwen4 runtime archive checksum mismatch")
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        program = archive.extractfile("ollama/0.40.26/libexec/lib/ollama/llama-server").read()
    if hashlib.sha256(program).hexdigest() != binary_sha:
        raise ValueError("Qwen4 runtime checksum mismatch")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        path = Path(tmp) / "server"
        path.write_bytes(program)
        path.chmod(0o700)
        path.replace(dest)
    return str(dest.resolve())


def local():
    path = folder()
    try:
        if all((path / e["name"]).is_file() and (path / e["name"]).stat().st_size == e["bytes"]
               for e in MANIFEST["files"]):
            return path
    except OSError:
        pass
    return None


def remove():
    # Keep unrelated user files, including licenses and any manually installed runtime.
    path = folder()
    if path.is_symlink() or not path.is_dir():
        raise ValueError("No managed Qwen4 directory")
    freed = 0
    for entry in MANIFEST["files"]:
        for suffix in ("", ".part"):
            p = path / (entry["name"] + suffix)
            if p.is_file() and not p.is_symlink():
                stat = p.stat()
                if stat.st_nlink == 1:
                    freed += stat.st_size
                p.unlink()
    return round(freed / 1e9, 1)


def partial():
    return any((folder() / (e["name"] + suffix)).is_file()
               for e in MANIFEST["files"] for suffix in ("", ".part")) and not local()


def fetch(entry, dest, progress):
    """Resume into a sibling file. A bad response must never replace a good shard."""
    import requests
    size = entry["bytes"]
    if dest.is_file() and dest.stat().st_size == size:
        with dest.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() == entry["sha256"]:
                return
    part = dest.with_name(dest.name + ".part")
    if part.is_symlink() or dest.is_symlink():
        raise ValueError("Refusing to overwrite a linked model file")
    offset = part.stat().st_size if part.exists() else 0
    if offset >= size:
        offset = 0
    url = f"https://huggingface.co/{REPO}/resolve/{REVISION}/{entry['name']}"
    headers = {"Range": f"bytes={offset}-"} if offset else {}
    with requests.get(url, headers=headers, stream=True, timeout=90) as response:
        response.raise_for_status()
        if response.status_code == 200:
            offset = 0
        elif response.status_code != 206 or not response.headers.get("Content-Range", "").startswith(f"bytes {offset}-"):
            raise ValueError("Unexpected response for the resumable download")
        with part.open("ab" if offset else "wb") as out:
            for chunk in response.iter_content(4 * 1024 * 1024):
                if out.tell() + len(chunk) > size:
                    raise ValueError("Unexpected model file size")
                out.write(chunk)
                progress(out.tell())
    if part.stat().st_size != size:
        raise ValueError(f"Incomplete download of {dest.name}. Choose Resume.")
    with part.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != entry["sha256"]:
            part.unlink()
            raise ValueError(f"Checksum mismatch for {dest.name}. Retry the download.")
    part.replace(dest)


def download(emit):
    path = folder()
    path.mkdir(parents=True, exist_ok=True)
    files = MANIFEST["files"]
    total = sum(e["bytes"] for e in files)
    required = total
    for entry in files:
        dest = path / entry["name"]
        part = path / (entry["name"] + ".part")
        if dest.is_file() and dest.stat().st_size == entry["bytes"]:
            required -= entry["bytes"]
        elif part.is_file() and part.stat().st_size < entry["bytes"]:
            required -= part.stat().st_size
    if shutil.disk_usage(path).free < required + 10**9:
        raise ValueError(f"Not enough free space for Qwen4. Allow {required / 1e9 + 1:.1f} GB.")
    emit({"total": total, "done": 0})
    runtime(install=True)
    done = 0
    for entry in files:
        fetch(entry, path / entry["name"], lambda n: emit({"done": min(done + n, total - 1)}))
        done += entry["bytes"]
        emit({"done": done})
    return str(path)
