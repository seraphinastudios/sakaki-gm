"""Texts as vectors, against a real local server."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from sakaki_gm.table import meaning
from sakaki_gm.table.meaning import Meaning, nearest
from sakaki_gm.table.teller import Model, NoAnswer, Teller


@pytest.fixture
def server():
    asked, reply = [], {"status": 200, "wait": 0, "rows": None}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            asked.append({**body, "path": self.path})
            time.sleep(reply["wait"])
            # Backwards, since only the index says which is which.
            rows = reply["rows"] if reply["rows"] is not None else [
                {"object": "embedding", "index": n, "embedding": [3.0 * len(text), 4.0 * len(text)]}
                for n, text in enumerate(body["input"])][::-1]
            sent = json.dumps({"object": "list", "model": "m", "data": rows, "usage": {"prompt_tokens": 1, "total_tokens": 1}}).encode()
            try:
                self.send_response(reply["status"])
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(sent)))
                self.end_headers()
                self.wfile.write(sent)
            except OSError:
                pass  # nobody waits any more

        def log_message(self, *_args):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True).start()
    yield {"base_url": f"http://127.0.0.1:{httpd.server_port}/v1", "api_key": "secret-key"}, asked, reply
    httpd.shutdown()
    httpd.server_close()


def test_each_text_gets_a_vector_of_length_one(server):
    settings, asked, _reply = server
    found = Meaning(settings, "some-model").of(["one  text", "", "another"])
    assert found == [[pytest.approx(0.6), pytest.approx(0.8)]] * 3
    assert asked[0]["path"] == "/v1/embeddings" and asked[0]["model"] == "some-model"
    assert set(asked[0]) == {"model", "input", "path"}, "some servers refuse a request that names an encoding"
    assert asked[0]["input"] == ["one text", "-", "another"]
    assert Meaning(settings, "some-model").of([]) == [] and len(asked) == 1


def test_a_nomic_model_is_told_what_is_looked_for(server):
    settings, asked, _reply = server
    model = Meaning(settings, "nomic-embed-text:v1.5")
    model.of(["a rope"])
    model.of(["teh roap"], asked=True)
    assert [one["input"] for one in asked] == [["search_document: a rope"], ["search_query: teh roap"]]


def test_many_texts_go_in_several_requests_and_long_ones_are_cut(server):
    settings, asked, _reply = server
    assert len(Meaning(settings, "m").of(["x" * 5000] * (meaning.AT_ONCE + 1))) == meaning.AT_ONCE + 1
    assert [len(one["input"]) for one in asked] == [meaning.AT_ONCE, 1]
    assert len(asked[0]["input"][0]) == meaning.LONGEST


@pytest.mark.parametrize("trouble", [
    {"status": 401}, {"status": 429}, {"status": 503}, {"wait": 0.6}, {"rows": []},
    {"rows": [{"object": "embedding", "index": 0, "embedding": [0.0, 0.0]}]},
    {"rows": [{"object": "embedding", "index": 1, "embedding": [1.0, 0.0]}]},
])
def test_after_a_failure_nobody_waits_again_for_a_while(server, trouble):
    settings, asked, reply = server
    now = [100.0]
    model = Meaning(settings, "m", clock=lambda: now[0])
    good = dict(reply)
    reply.update(trouble)
    with pytest.raises(NoAnswer) as said:
        model.of(["a"], deadline=0.2)
    assert "secret-key" not in str(said.value)
    reply.update(good)
    with pytest.raises(NoAnswer, match="a moment ago"):
        model.of(["a"])
    assert len(asked) == 1
    now[0] += meaning.REST_SECONDS
    assert len(model.of(["a"])) == 1


def test_only_a_server_at_home_is_asked():
    with pytest.raises(NoAnswer, match="NotLocalError"):
        Meaning({"base_url": "https://example.com/v1", "api_key": "k"}, "m").of(["a"])


def test_the_nearest_come_first():
    among = [[0.0, 1.0], [1.0, 0.0], [0.6, 0.8]]
    assert nearest([1.0, 0.0], among, 2) == [(1, 1.0), (2, 0.6)]
    assert nearest([1.0, 0.0], [], 2) == []


def test_the_lines_beside_a_teller_have_it_too():
    settings = {"base_url": "http://127.0.0.1:1/v1", "api_key": "k"}
    teller = Teller(settings, [Model("m")])
    assert teller.meaning is None and teller.aside().meaning is None
    teller.meaning = Meaning(settings, "e")
    assert teller.aside().aside().meaning is teller.meaning
