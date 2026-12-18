"""Reproduce an ambiguous failed POST under the real requests adapter."""
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from FunPayAPI import Account
from FunPayAPI.common.exceptions import RequestFailedError


def test_nonreplay_post_preserves_default_transport_but_never_retries_or_redirects(monkeypatch):
    counts=Counter()

    class Fixture(BaseHTTPRequestHandler):
        def log_message(self,*_args):
            pass

        def do_POST(self):
            counts[self.path]+=1
            self.rfile.read(int(self.headers["Content-Length"]))
            if self.path=="/drop":
                self.close_connection=True
                return
            if self.path=="/bounce":
                self.send_response(307)
                self.send_header("Location","/duplicate")
            elif self.path in {"/already-done","/ordinary"} and counts[self.path]==1:
                # The request arrived and might have been applied. The
                # status alone can't tell the caller it is safe to repeat.
                self.send_response(503)
            else:
                self.send_response(200)
            self.send_header("Content-Length","0")
            self.end_headers()

    account=Account("fixture-key",locale="ru",requests_timeout=1)
    account.session.trust_env=False
    replay=Retry(total=3,allowed_methods={"GET","POST"},status_forcelist=[503])
    adapter=HTTPAdapter(max_retries=replay)
    with ThreadingHTTPServer(("127.0.0.1",0),Fixture) as server:
        origin=f"http://127.0.0.1:{server.server_port}/"
        account.session.mount(origin,adapter)
        monkeypatch.setattr(account,"normalize_url",lambda route,_locale=None:origin+route.removeprefix("/"))
        thread=Thread(target=server.serve_forever)
        thread.start()
        try:
            for path in ("already-done","bounce"):
                with pytest.raises(RequestFailedError):
                    account.method("post",path,{},{"operation":"fixture"},raise_not_200=True,allow_replay=False)
                assert adapter.max_retries is replay
            with pytest.raises(requests.RequestException):
                account.method("post","drop",{},{"operation":"fixture"},raise_not_200=True,allow_replay=False)
            assert adapter.max_retries is replay
            assert account.method("post","ordinary",{},{"operation":"fixture"},raise_not_200=True).status_code==200
            assert dict(counts)=={"/already-done":1,"/bounce":1,"/drop":1,"/ordinary":2}
        finally:
            server.shutdown()
            thread.join(timeout=3)
