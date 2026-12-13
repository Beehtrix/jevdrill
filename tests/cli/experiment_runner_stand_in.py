"""Perform the actions in the instruction file passed on the command line."""

import json
import os
import subprocess
import sys
from contextlib import ExitStack
from pathlib import Path
from time import monotonic, sleep


def main() -> int:
    instructions = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    with ExitStack() as resources:
        if "lock_file" in instructions:
            stream = resources.enter_context(open(instructions["lock_file"], "r+b", buffering=0))
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(stream.fileno(), fcntl.LOCK_EX)

        Path(instructions["marker"]).write_text(str(os.getpid()), encoding="ascii")
        if "child" in instructions:
            subprocess.Popen(
                [sys.executable, "-I", "-S", "-B", __file__, instructions["child"]],
                stdin=subprocess.DEVNULL,
                close_fds=True,
            )
        if "leaving_child" in instructions:
            leave = (
                {"creationflags": subprocess.CREATE_BREAKAWAY_FROM_JOB}
                if sys.platform == "win32"
                else {"start_new_session": True}
            )
            subprocess.Popen(
                [sys.executable, "-I", "-S", "-B", __file__, instructions["leaving_child"]],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                **leave,
            )
        if "read_count" in instructions:
            count = len(sys.stdin.buffer.read())
            Path(instructions["read_count"]).write_text(str(count), encoding="ascii")
        if instructions.get("environment"):
            os.write(1, json.dumps(dict(os.environ)).encode())
        if "output" in instructions:
            os.write(1, instructions["output"].encode())
        if instructions.get("flood"):
            block = b"x" * 65_536
            while True:
                os.write(1, block)
        if instructions.get("close_output"):
            with open(os.devnull, "wb") as null:
                os.dup2(null.fileno(), 1)
        if "exit_when" in instructions:
            end = monotonic() + instructions["sleep"]
            while monotonic() < end and not Path(instructions["exit_when"]).exists():
                sleep(0.01)
        else:
            sleep(instructions.get("sleep", 0))
        if "finished" in instructions:
            Path(instructions["finished"]).touch()
    return instructions.get("status", 0)


if __name__ == "__main__":
    raise SystemExit(main())
