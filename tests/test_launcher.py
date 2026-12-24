import hashlib
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest

import qwen_runtime
from launch import storage_paths


def test_ascii_checkout_keeps_local_install(tmp_path):
    root = Path("C:/projects/SupportIQ")
    local = root / ".local" / "demo"
    assert storage_paths(root, tmp_path) == (local, local)


def test_unicode_checkouts_share_runtime_only(tmp_path):
    first = Path("C:/проекты/SupportIQ")
    second = Path("C:/копии/SupportIQ")
    runtime, state = storage_paths(first, tmp_path)
    other_runtime, other_state = storage_paths(second, tmp_path)
    assert runtime == other_runtime == tmp_path / "SupportIQ"
    assert state.parent == other_state.parent == runtime / "instances"
    assert state.name.isascii() and state != other_state
    assert storage_paths(first, tmp_path) == (runtime, state)


@pytest.fixture
def installer(monkeypatch, tmp_path):
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr("ollama.exe", b"test package")
    package = buffer.getvalue()
    monkeypatch.setattr(qwen_runtime, "portable", lambda: tmp_path)
    monkeypatch.setattr(qwen_runtime, "SIZE", len(package))
    monkeypatch.setattr(qwen_runtime, "CHECKSUM", hashlib.sha256(package).hexdigest())
    return tmp_path / qwen_runtime.ARCHIVE, package


@pytest.mark.parametrize("interrupted", [False, True])
def test_bad_archive_starts_fresh_download(installer, monkeypatch, interrupted):
    archive, package = installer
    archive.write_bytes(b"!" if interrupted else b"!" + package[1:])
    previous = archive.with_name(archive.name + ".corrupt-old")
    previous.write_bytes(b"older copy")
    resumed = []

    def download(args, *, check):
        assert check and Path(args[args.index("-o") + 1]) == archive
        resumed.append("-C" in args)
        if resumed[-1]:
            archive.write_bytes(archive.read_bytes() + package[1:])
        else:
            assert not archive.exists()
            archive.write_bytes(package)

    monkeypatch.setattr(qwen_runtime.subprocess, "run", download)
    assert qwen_runtime.install_ollama().read_bytes() == b"test package"
    assert resumed == ([True, False] if interrupted else [False])
    assert previous.read_bytes() == b"older copy"
    damaged = set(archive.parent.glob(archive.name + ".corrupt-*")) - {previous}
    assert len(damaged) == 1 and damaged.pop().read_bytes() == b"!" + package[1:]


def test_valid_archive_is_reused_offline(installer, monkeypatch):
    archive, package = installer
    archive.write_bytes(package)

    def unexpected_download(*args, **kwargs):
        pytest.fail("Исправный архив не требует повторной загрузки")

    monkeypatch.setattr(qwen_runtime.subprocess, "run", unexpected_download)
    assert qwen_runtime.install_ollama().read_bytes() == b"test package"


def test_invalid_retry_is_saved_and_never_extracted(installer, monkeypatch):
    archive, package = installer
    archive.write_bytes(b"!" + package[1:])

    def download(args, *, check):
        assert "-C" not in args
        archive.write_bytes(b"?" + package[1:])

    monkeypatch.setattr(qwen_runtime.subprocess, "run", download)
    with pytest.raises(SystemExit, match="SHA-256"):
        qwen_runtime.install_ollama()
    assert not archive.exists()
    assert not (archive.parent / "ollama.exe").exists()
    damaged = archive.parent.glob(archive.name + ".corrupt-*")
    assert {p.read_bytes() for p in damaged} == {b"!" + package[1:], b"?" + package[1:]}
