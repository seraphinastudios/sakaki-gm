"""The model client against a real local streaming server."""
import contextlib
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from sakaki_gm.table.prompts import InvalidAnswer
from sakaki_gm.table.teller import (
    Model, NoAnswer, Teller, WrongKey, _whole_sentences, _without_thinking,
)


@pytest.fixture
def server():
    """Each model name maps to a list of replies, used in order."""
    replies, asked = {}, []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            asked.append(body)
            # The name as the test wrote it, not as the request sent it.
            name = next(known for known in replies if known == body["model"])
            queue = replies[name]
            reply = queue.pop(0) if len(queue) > 1 else queue[0]
            if isinstance(reply, int):
                self.send_response(reply)
                self.end_headers()
                return
            if reply == "silent":
                time.sleep(1)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("x-litellm-model-id", f"machine-of-{name}")
            self.end_headers()
            for piece in reply:
                if piece == "break":
                    return
                if piece == "stall":
                    time.sleep(1)
                    return
                if isinstance(piece, bytes):
                    self.wfile.write(b"data: " + piece + b"\n\n")
                    continue
                finish = piece if piece in ("stop", "length") else None
                chunk = {"id": "1", "object": "chat.completion.chunk", "created": 1, "model": "m",
                         "choices": [{"index": 0, "finish_reason": finish,
                                      "delta": {} if finish else {"content": piece}}]}
                self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                self.wfile.flush()
            with contextlib.suppress(OSError):
                self.wfile.write(b"data: [DONE]\n\n")

        def log_message(self, *_args):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    settings = {"base_url": f"http://127.0.0.1:{httpd.server_port}/v1", "api_key": "k"}
    yield replies, asked, settings
    httpd.shutdown()
    httpd.server_close()


def teller(settings, **options):
    return Teller(settings, [Model("first"), Model("second", {"reasoning_effort": "none"})],
                  **{"first_words": 0.3, "busy_waits": (), **options})


def hear(talker, messages=({"role": "user", "content": "go"},)):
    heard = []
    answer = talker.tell(list(messages), heard.append, lambda: heard.append(None))
    return answer, heard


def test_text_streams_and_names_its_machine(server):
    replies, asked, settings = server
    replies["first"] = [["The mill ", "stands.", "stop"]]
    answer, heard = hear(teller(settings))
    assert (answer.value, answer.machine) == ("The mill stands.", "machine-of-first")
    assert heard == ["The mill ", "stands."]
    assert "reasoning_effort" not in asked[0]


@pytest.mark.parametrize("bad", ["silent", 503, 429, 403])
def test_silence_or_refusal_moves_to_the_next_model(server, bad):
    replies, asked, settings = server
    replies.update(first=[bad], second=[["Yes.", "stop"]])
    answer, heard = hear(teller(settings))
    assert answer.model == "second" and heard == ["Yes."]
    assert [body["model"] for body in asked] == ["first", "second"]
    assert asked[1]["reasoning_effort"] == "none"


def test_a_busy_key_is_tried_again_and_never_named(server):
    replies, asked, settings = server
    replies.update(first=[429, 429, ["Yes.", "stop"]], second=[["No.", "stop"]])
    answer, heard = hear(teller(settings, busy_waits=(0.01, 0.01)))
    assert answer.model == "first" and heard == ["Yes."] and len(asked) == 3
    replies.update(first=[429], second=[429])
    with pytest.raises(NoAnswer) as failed:
        hear(teller(settings))
    assert str(failed.value) == (
        "first: too many calls at once with this key; second: too many calls at once with this key")


def test_the_servers_own_words_are_not_repeated(server):
    replies, _asked, settings = server
    replies.update(first=[403], second=[[b'{"error": {"message": "key abcdef"}}']])
    with pytest.raises(NoAnswer) as failed:
        hear(teller(settings))
    assert str(failed.value) == "first: the model server answered 403; second: APIError"


@pytest.mark.parametrize("end", ["break", "stall"])
def test_a_story_that_breaks_off_is_withdrawn(server, end):
    replies, _asked, settings = server
    replies.update(first=[["Half", end]], second=[["Whole.", "stop"]])
    answer, heard = hear(teller(settings))
    assert heard == ["Half", None, "Whole."] and answer.value == "Whole."


@pytest.mark.parametrize("junk", [
    b'{"choices": [', b'{"choices": [{"index": 0, "delta": null}]}', b'{"error": {"message": "no"}}',
])
def test_a_garbled_stream_is_withdrawn(server, junk):
    replies, _asked, settings = server
    replies.update(first=[["Half", junk, "stop"]], second=[["Whole.", "stop"]])
    answer, heard = hear(teller(settings))
    assert heard == ["Half", None, "Whole."] and answer.value == "Whole."


def test_thinking_in_another_field_does_not_count_as_words(server):
    replies, _asked, settings = server
    thought = b'{"choices": [{"index": 0, "delta": {"reasoning_content": "hm"}}]}'
    replies.update(first=[[thought] * 5 + ["Late.", "stop"]], second=[["Yes.", "stop"]])
    now = [0.0]

    def clock():
        now[0] += 0.2
        return now[0]

    assert hear(teller(settings, clock=clock))[0].model == "second"


def test_a_dead_second_choice_is_not_asked_first_every_time(server):
    replies, asked, settings = server
    replies.update(first=[503, ["A.", "stop"]], second=[["B.", "stop"], 503])
    talker = teller(settings)
    for _ in range(4):
        hear(talker)
    assert [b["model"] for b in asked] == ["first", "second", "second", "first", "first", "first"]


def test_after_a_switch_it_stays_for_a_while(server):
    replies, asked, settings = server
    replies.update(first=[503], second=[["Yes.", "stop"]])
    now = [0.0]
    talker = teller(settings, clock=lambda: now[0])
    hear(talker), hear(talker)
    now[0] = 301
    hear(talker)
    assert [b["model"] for b in asked] == ["first", "second", "second", "first", "second"]


def test_two_slow_starts_in_a_row_switch_but_one_does_not(server):
    replies, asked, settings = server
    replies.update(first=[["A.", "stop"]], second=[["B.", "stop"]])
    now, step = [0.0], [0.0]

    def clock():
        now[0] += step[0]
        return now[0]

    talker = teller(settings, clock=clock)
    for step[0] in (11, 0, 11, 11, 0):
        hear(talker)
    assert [b["model"] for b in asked] == ["first"] * 4 + ["second"]


def test_no_model_left(server):
    replies, _asked, settings = server
    replies.update(first=[503], second=[["stop"]])
    with pytest.raises(NoAnswer, match="second said nothing"):
        hear(teller(settings))


def test_a_wrong_key_is_not_hidden_by_the_next_model(server):
    replies, asked, settings = server
    replies.update(first=[401], second=[["Yes.", "stop"]])
    with pytest.raises(WrongKey, match="refuses the key"):
        hear(teller(settings))
    assert len(asked) == 1


def _read(raw):
    if "ok" not in raw:
        raise InvalidAnswer('"ok" is missing.')
    return raw["ok"]


def test_broken_json_gets_one_more_try_with_the_reason(server):
    replies, asked, settings = server
    replies["first"] = [['{"no": 1}', "stop"], ['{"ok": 2}', "stop"]]
    answer = teller(settings).ask_json([{"role": "user", "content": "go"}], {"type": "object"}, _read)
    assert answer.value == 2
    assert '"ok" is missing.' in asked[1]["messages"][-1]["content"]
    assert asked[0]["response_format"]["json_schema"]["strict"] is True


def test_twice_broken_json_goes_to_the_next_model(server):
    replies, asked, settings = server
    replies.update(first=[['{"cut', "length"]], second=[['{"ok": 3}', "stop"]])
    answer = teller(settings).ask_json([{"role": "user", "content": "go"}], {"type": "object"}, _read)
    assert (answer.value, answer.model, len(asked)) == (3, "second", 3)


def test_thinking_is_never_shown(server):
    replies, _asked, settings = server
    replies["first"] = [["<thi", "nk>the secret", "</think>", "Hello.", "stop"]]
    answer, heard = hear(teller(settings))
    assert answer.value == "Hello." and heard == ["Hello."]
    assert _without_thinking("<think>never closed") == ""


def test_thinking_without_an_opening_tag_is_withdrawn(server):
    replies, _asked, settings = server
    replies["first"] = [["my plan", "</think>Hello.", "stop"]]
    answer, heard = hear(teller(settings))
    assert answer.value == "Hello." and heard == ["my plan", None, "Hello."]


@pytest.mark.parametrize("text", ["[" * 100_000, '{"ok": "\\ud800"}'])
def test_strange_json_is_handled(server, text):
    replies, _asked, settings = server
    replies.update(first=[[text, "stop"]], second=[['{"ok": "?"}', "stop"]])
    answer = teller(settings).ask_json([{"role": "user", "content": "go"}], {}, _read)
    assert answer.value == "?"


def test_an_answer_that_ran_out_of_room_ends_with_a_sentence(server):
    replies, _asked, settings = server
    replies["first"] = [["He nods. She tur", "length"]]
    assert hear(teller(settings))[0].value == "He nods."
    assert _whole_sentences("no end at all") == "no end at all"
