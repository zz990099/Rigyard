"""Real pipes, process deadlines and cancellation must remain bounded."""

import os
import sys
import threading
import time

import pytest

from rigyard.errors import DeviceExecutionError
from rigyard.execution.process import BoundedProcessExecutor, Deadline


def execute(code, **kwargs):
    return BoundedProcessExecutor().run(
        (sys.executable, "-c", code), deadline=kwargs.pop("deadline", Deadline.after(3)), **kwargs
    )


def test_stdin_dual_output_and_streaming(tmp_path):
    events = []
    data = "机器人🚀" * 20000
    result = execute(
        'import sys; s=sys.stdin.read(); sys.stdout.write(s); sys.stderr.write("error"*10000)',
        stdin=data,
        stdout_limit=None,
        sink=lambda stream, chunk: events.append((stream, chunk)),
        cwd=tmp_path,
        environment={**os.environ, "TEST_ONLY": "yes"},
    )
    assert result.ok
    assert b"".join(c for name, c in events if name == "stdout").decode() == data
    assert len(result.stdout) <= 65536 and len(result.stderr) == 16384
    assert any(name == "stderr" for name, _ in events)


def test_stdout_limit_stops_infinite_writer():
    result = execute('import os\nwhile True: os.write(1,b"x"*8192)', stdout_limit=1024)
    assert result.reason == "stdout_limit"
    assert len(result.stdout) == 1024
    assert not result.ok


def test_deadline_and_cancellation():
    started = time.monotonic()
    result = execute("import time; time.sleep(30)", deadline=Deadline.after(0.05))
    assert result.reason == "timeout"
    assert time.monotonic() - started < 2
    cancel = threading.Event()
    cancel.set()
    assert execute("pass", cancel=cancel).reason == "cancelled"


def test_deadline_after_closed_pipes_still_applies():
    result = execute(
        "import os,time; os.close(1); os.close(2); time.sleep(3)", deadline=Deadline.after(0.1)
    )
    assert result.reason == "timeout"


def test_broken_stdin_is_reaped():
    result = execute('import os; os.close(0); print("ok")', stdin="x" * 1000000)
    assert result.ok and result.stdout.strip() == b"ok"


def test_sink_exception_cleans_up():
    def fail(*_):
        raise RuntimeError("sink failed")

    with pytest.raises(RuntimeError, match="sink failed"):
        execute('import os,time; os.write(1,b"hello"); time.sleep(20)', sink=fail)


@pytest.mark.parametrize("argv", [(), ("bad\x00path",), ("/not/a/real/program",)])
def test_invalid_program_is_wrapped(argv):
    with pytest.raises(DeviceExecutionError):
        BoundedProcessExecutor().run(argv, deadline=Deadline.after(1))


def test_returncode_and_no_implicit_shell(tmp_path):
    assert execute("import sys; sys.exit(7)").returncode == 7
    result = BoundedProcessExecutor().run(
        ("/bin/echo", "$(touch secret); $HOME"), deadline=Deadline.after(1), cwd=tmp_path
    )
    assert result.stdout.strip() == b"$(touch secret); $HOME"
    assert not (tmp_path / "secret").exists()


def test_cancellation_after_both_output_pipes_close():
    cancel = threading.Event()
    timer = threading.Timer(0.1, cancel.set)
    timer.start()
    started = time.monotonic()
    try:
        result = execute(
            "import os,time; os.close(1); os.close(2); time.sleep(30)",
            cancel=cancel,
            deadline=Deadline.after(10),
        )
    finally:
        timer.cancel()
        timer.join()
    assert result.reason == "cancelled"
    assert time.monotonic() - started < 2
