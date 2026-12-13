"""Cross-process reservation for cooperating local storyboard operations."""
from pathlib import Path
import os
import tempfile
import urllib.request
import urllib.error
import json


class GPUReservation:
    def __init__(self,path=None):self.path=Path(path or Path(tempfile.gettempdir())/'storyboard-agent-gpu.lock');self.file=None

    def acquire(self):
        self.path.parent.mkdir(parents=True,exist_ok=True);self.file=self.path.open('a+b')
        self.file.seek(0,2)
        if self.file.tell()==0:self.file.write(b'0');self.file.flush()
        self.file.seek(0)
        try:
            if os.name=='nt':
                import msvcrt
                msvcrt.locking(self.file.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(self.file,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError:
            self.file.close();self.file=None
            raise ValueError('Another managed GPU operation is running. Wait for its reservation to finish.')
        return self

    def release(self):
        if self.file:self.file.close();self.file=None


def check_other_engines(current_url='http://127.0.0.1:8188',resuming=False):
    urls=[] if resuming and current_url.rstrip('/')=='http://127.0.0.1:8765' else ['http://127.0.0.1:8765/health']
    urls += [f'http://127.0.0.1:{p}/queue' for p in (8188,8192,8193,8194,8294) if current_url.rstrip('/')!=f'http://127.0.0.1:{p}']
    for url in urls:
        try:
            with urllib.request.urlopen(url,timeout=3) as response:state=json.load(response)
        except urllib.error.URLError:continue
        if state.get('jobs_in_progress') or state.get('jobs_queued') or state.get('queue_running') or state.get('queue_pending'):
            raise ValueError('Another local engine has queued or running GPU work. Wait before submitting this workflow.')
