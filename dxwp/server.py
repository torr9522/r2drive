import concurrent.futures
import socket
import threading
from http.server import HTTPServer

from dxwp.config import MAX_HTTP_WORKERS, SOCKET_TIMEOUT_SECONDS


class BoundedThreadingHTTPServer(HTTPServer):
    """Low-RAM HTTPServer using a bounded ThreadPoolExecutor and per-socket timeouts."""

    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 64

    def __init__(self, server_address, RequestHandlerClass, max_workers=None, socket_timeout=None):
        self.max_workers = max(4, int(max_workers or MAX_HTTP_WORKERS))
        self.socket_timeout = max(10, int(socket_timeout or SOCKET_TIMEOUT_SECONDS))
        self._pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=self.max_workers,
            thread_name_prefix="dxwp-http",
        )
        self._active_lock = threading.Lock()
        self._active_requests = 0
        super().__init__(server_address, RequestHandlerClass)

    @property
    def active_requests(self):
        with self._active_lock:
            return self._active_requests

    def _run_request(self, request, client_address):
        with self._active_lock:
            self._active_requests += 1
        try:
            try:
                request.settimeout(self.socket_timeout)
            except OSError:
                pass
            self.finish_request(request, client_address)
        except (BrokenPipeError, ConnectionResetError, socket.timeout, TimeoutError):
            pass
        except Exception:
            self.handle_error(request, client_address)
        finally:
            self.shutdown_request(request)
            with self._active_lock:
                self._active_requests -= 1

    def process_request(self, request, client_address):
        try:
            self._pool.submit(self._run_request, request, client_address)
        except RuntimeError:
            self.shutdown_request(request)

    def server_close(self):
        try:
            super().server_close()
        finally:
            self._pool.shutdown(wait=False, cancel_futures=False)
