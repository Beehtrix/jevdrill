from pathlib import Path

from jevdrill.integrations.archive import maintenance_lock


def test_refused_first_write_reports_not_acquired(tmp_path, monkeypatch):
    path = tmp_path / "maintenance.lock"
    real_open = Path.open

    class RefusingStream:
        def __init__(self, stream, buffered):
            self._stream = stream
            self._buffered = buffered
            self._pending = b""

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            if self._buffered and self._pending:
                raise PermissionError(13, "Permission denied")
            self._stream.close()

        def seek(self, *args):
            return self._stream.seek(*args)

        def write(self, data):
            if self._buffered:
                self._pending += data
                return len(data)
            raise PermissionError(13, "Permission denied")

        def flush(self):
            raise PermissionError(13, "Permission denied")

        def fileno(self):
            return self._stream.fileno()

    def open_with_refused_write(self, *args, **kwargs):
        stream = real_open(self, *args, **kwargs)
        if self == path:
            return RefusingStream(stream, kwargs.get("buffering", -1) != 0)
        return stream

    monkeypatch.setattr(Path, "open", open_with_refused_write)

    with maintenance_lock(path) as acquired:
        assert not acquired

    monkeypatch.undo()
    with maintenance_lock(path) as acquired:
        assert acquired
