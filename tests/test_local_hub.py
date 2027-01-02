import os
import shutil
import signal
import socket
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx


def test_the_local_hub_signs_its_user_in_and_leaves_nothing_behind():
    with socket.create_server(("127.0.0.1", 0)) as s:
        port = str(s.getsockname()[1])
    with TemporaryDirectory() as tmp:
        if os.geteuid() == 0:   # then the cluster runs as another user
            shutil.chown(tmp, "postgres")
        with subprocess.Popen([sys.executable, "-m", "scripts.local_hub", "--port", port],
                              cwd=Path(__file__).parent.parent, env={**os.environ, "TMPDIR": tmp},
                              stdout=subprocess.PIPE, text=True) as hub:
            words = hub.stdout.readline().split()
            with httpx.Client(base_url=words[0], transport=httpx.HTTPTransport(retries=5)) as c:
                assert c.post("/login", data={"user_id": 1, "password": words[-1]}).is_redirect
                assert len(c.get("/api/list").json()["docs"]) == 6
            hub.send_signal(signal.SIGINT)
        assert (hub.returncode, os.listdir(tmp)) == (0, [])
