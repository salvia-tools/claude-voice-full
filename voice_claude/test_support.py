"""各試験の上限と、試験が起動した子の強制回収。"""
import _thread
import os
import signal
import subprocess
import threading
import tempfile
import time
from unittest.mock import patch
import unittest

# 起動元を強制終了する試験でも、試験専用の孫を回収する。
if os.name != 'nt':
    import ctypes
    ctypes.CDLL(None).prctl(36, 1, 0, 0, 0)

_original_run = unittest.TestCase.run
_original_popen = subprocess.Popen
_active = threading.local()


def clean_directory(temporary, seconds=15):
    """Windows は、終わりかけのプロセスが開いているファイルを消せない (WinError 32)。閉じるまで待って消す。"""
    deadline = time.monotonic() + seconds
    while True:
        try:
            return temporary.cleanup()
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(.2)


def _reap(proc):
    try:
        proc.kill()
    except OSError:
        pass
    proc.wait(timeout=5)


class TrackedPopen(_original_popen):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        case = getattr(_active, 'case', None)
        if case is not None:
            case._test_children.append(self)
            case.addCleanup(_reap, self)


def _run(self, result=None):
    self._test_children = []
    _active.case = self
    directory = tempfile.TemporaryDirectory()
    self.addCleanup(clean_directory, directory)
    environment = patch.dict(os.environ, {'CLAUDE_VOICE_RUNTIME': directory.name,
        'XDG_RUNTIME_DIR': directory.name, 'LOCALAPPDATA': directory.name + '/local',
        'APPDATA': directory.name + '/roaming', 'CLAUDE_VOICE_HOLD': '',
        'CLIP_TTS_SOCK': '', 'CLAUDE_VOICE_EAR_SOCK': ''})
    environment.start()
    self.addCleanup(environment.stop)
    expired = threading.Event()
    def interrupt(*args):
        expired.set()
        if os.name == 'nt':
            for proc in self._test_children:
                _reap(proc)
            _thread.interrupt_main()
        else:
            raise TimeoutError('試験が120秒を超えました')
    timer = None
    previous = None
    try:
        if threading.current_thread() is threading.main_thread():
            if os.name == 'nt':
                timer = threading.Timer(120, interrupt)
                timer.daemon = True
                timer.start()
            else:
                previous = signal.signal(signal.SIGALRM, interrupt)
                signal.alarm(120)
        return _original_run(self, result)
    except KeyboardInterrupt:
        if not expired.is_set():
            raise
        import sys
        if result is None:
            result = self.defaultTestResult()
        result.addError(self, sys.exc_info())
        return result
    finally:
        if timer:
            timer.cancel()
        if previous is not None:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, previous)
        self.doCleanups()
        _active.case = None


if not getattr(unittest.TestCase.run, '_bounded', False):
    _run._bounded = True
    unittest.TestCase.run = _run
    subprocess.Popen = TrackedPopen
