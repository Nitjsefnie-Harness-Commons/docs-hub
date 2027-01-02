import os
import re
import signal
import socket
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx


def test_the_local_hub_signs_its_user_in_and_leaves_nothing_behind():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = str(s.getsockname()[1])
    with TemporaryDirectory() as tmp:
        os.chmod(tmp, 0o711)   # as root the cluster runs as another user
        with subprocess.Popen([sys.executable, "-m", "scripts.local_hub", "--port", port],
                              cwd=Path(__file__).parent.parent, env={**os.environ, "TMPDIR": tmp},
                              stdout=subprocess.PIPE, text=True) as hub:
            url, password = re.match(r"(\S+) .*password (\S+),", hub.stdout.readline()).groups()
            with httpx.Client(base_url=url, transport=httpx.HTTPTransport(retries=5)) as c:
                assert c.post("/login", data={"user_id": 1, "password": password}).is_redirect
                assert len(c.get("/api/list").json()["docs"]) == 6
            hub.send_signal(signal.SIGINT)
        assert (hub.returncode, os.listdir(tmp)) == (0, [])
