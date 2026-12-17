from pathlib import Path

from jevdrill.integrations.archive import maintenance_lock


def test_refused_first_write_reports_not_acquired(tmp_path, monkeypatch):
    path = tmp_path / "maintenance.lock"
    real_open = Path.open

    class RefusingStream:
        def __init__(self, stream):
            self._stream = stream

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            self._stream.close()

        def seek(self, *args):
            return self._stream.seek(*args)

        def write(self, data):
            return self._stream.write(data)

        def flush(self):
            raise PermissionError(13, "Permission denied")

        def fileno(self):
            return self._stream.fileno()

    def open_with_refused_write(self, *args, **kwargs):
        stream = real_open(self, *args, **kwargs)
        if self == path:
            return RefusingStream(stream)
        return stream

    monkeypatch.setattr(Path, "open", open_with_refused_write)

    with maintenance_lock(path) as acquired:
        assert not acquired

    monkeypatch.undo()
    with maintenance_lock(path) as acquired:
        assert acquired
