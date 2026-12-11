###############################################################################
#   ilastik: interactive learning and segmentation toolkit
#
#       Copyright (C) 2011-2021, the ilastik developers
#                                <team@ilastik.org>
#
# This program is free software; you can redistribute it and/or
# modify it under the terms of the GNU General Public License
# as published by the Free Software Foundation; either version 2
# of the License, or (at your option) any later version.
#
# In addition, as a special exception, the copyright holders of
# ilastik give you permission to combine ilastik with applets,
# workflows and plugins which are not covered under the GNU
# General Public License.
#
# See the LICENSE file for details. License information is also available
# on the ilastik web site at:
#          http://ilastik.org/license.html
###############################################################################
import json
import logging
import os
import platform
import subprocess
import tempfile
import time
from contextlib import suppress
from typing import List, Optional

import grpc
import psutil
from tiktorch.proto.utils_pb2 import Empty
from tiktorch.proto.inference_pb2_grpc import FlightControlStub

logger = logging.getLogger(__name__)


def _read_connection_data(process, path):
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"Local TikTorch server exited with code {process.returncode}")
        try:
            with open(path) as connection_file:
                return json.load(connection_file)
        except (FileNotFoundError, json.JSONDecodeError):
            # TikTorch creates the file before it finishes writing the address.
            time.sleep(0.1)
    raise RuntimeError("Timed out waiting for the local TikTorch server address")


class LocalServerLauncher:
    _executable_path: List[str]
    _process: Optional[subprocess.Popen]

    def __init__(self, executable_path: List[str]) -> None:
        self._executable_path = executable_path
        self._process = None
        self._conn_data = None

    @property
    def _proc_env(self):
        """Modified env for tiktorch server subprocess"""
        env = os.environ.copy()
        if platform.system().lower() == "darwin" and platform.machine().lower() == "arm64":
            # pytorch versions up to the 2.6 don't support all operations (esp 3d) on MPS
            # this env variable allows falling back to CPU for those networks instead of failing
            # see for current status https://github.com/pytorch/pytorch/issues/141287
            if "PYTORCH_ENABLE_MPS_FALLBACK" not in env:
                env["PYTORCH_ENABLE_MPS_FALLBACK"] = "1"
                logging.info(f"Added 'PYTORCH_ENABLE_MPS_FALLBACK=1' to tiktorch env.")

        return env

    def start(self):
        if self._process:
            raise RuntimeError(f"Local server is already running (pid:{self._process.pid})")

        logger.info("Starting local TikTorchServer")

        with tempfile.TemporaryDirectory(prefix="tiktorch_connection") as conn_dir:
            conn_param_path = os.path.join(conn_dir, "conn.json")
            cmd = self._executable_path + ["--port", "0", "--addr", "127.0.0.1", "--connection-file", conn_param_path]

            process = self._process = subprocess.Popen(cmd, env=self._proc_env)
            try:
                conn_data = _read_connection_data(process, conn_param_path)
                address = f"{conn_data['addr']}:{conn_data['port']}"
                self._conn_data = conn_data
                # The connection file can be written before the gRPC server begins serving.
                with grpc.insecure_channel(address) as channel:
                    FlightControlStub(channel).Ping(Empty(), timeout=5, wait_for_ready=True)
                return address
            except BaseException:
                self.stop()
                raise

    def stop(self):
        logger.info("stopping local tiktorch instance")
        process = self._process
        if process is None:
            raise RuntimeError("Local server is not running")

        try:
            if process.poll() is not None:
                return
            if self._conn_data is not None:
                address = f"{self._conn_data['addr']}:{self._conn_data['port']}"
                try:
                    with grpc.insecure_channel(address) as channel:
                        FlightControlStub(channel).Shutdown(Empty(), timeout=2)
                    process.wait(timeout=2)
                    return
                except (grpc.RpcError, subprocess.TimeoutExpired):
                    logger.debug("Graceful TikTorch shutdown failed", exc_info=True)

            # Startup or graceful shutdown can fail before the server can clean up its workers.
            with suppress(psutil.NoSuchProcess):
                children = psutil.Process(process.pid).children(recursive=True)
                for child in children:
                    with suppress(psutil.NoSuchProcess):
                        child.terminate()
                _, alive = psutil.wait_procs(children, timeout=3)
                for child in alive:
                    with suppress(psutil.NoSuchProcess):
                        child.kill()
            process.kill()
            process.wait()
        finally:
            self._process = None
            self._conn_data = None
