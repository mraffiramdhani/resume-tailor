"""AgyLLM against a fake `agy acp` server (a small JSON-RPC-over-stdio script), so these run offline."""
import json
import sys

import pytest

from tailor.llm import agy

FAKE_SERVER = r'''
import json, sys
mode, log_path = sys.argv[1], sys.argv[2]
log = open(log_path, "a", encoding="utf-8")

def send(message):
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()

def update(u):
    send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "s1", "update": u}})

def chunk(kind, text):
    update({"sessionUpdate": kind, "content": {"type": "text", "text": text}})

for line in sys.stdin:
    log.write(line); log.flush()
    msg = json.loads(line)
    method, rid = msg.get("method"), msg.get("id")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": rid, "result": {"protocolVersion": 1}})
    elif method == "session/new":
        if mode == "auth":
            send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32000, "message": "Authentication required"}})
        else:
            send({"jsonrpc": "2.0", "id": rid, "result": {"sessionId": "s1", "configOptions": [
                {"id": "model", "options": [{"value": "gemini-4-neon"}, {"value": "gemini-4-carbon"}]}]}})
    elif method == "session/prompt":
        if mode == "tool":
            chunk("agent_message_chunk", "Let me read a file first.")
            update({"sessionUpdate": "tool_call", "toolCallId": "t1", "title": "Read notes.txt"})
            send({"jsonrpc": "2.0", "id": 99, "method": "session/request_permission", "params": {
                "sessionId": "s1", "options": [{"optionId": "yes", "kind": "allow_once"},
                                               {"optionId": "no", "kind": "reject_once"}]}})
            log.write(sys.stdin.readline()); log.flush()  # the client's answer
        chunk("agent_thought_chunk", "thinking about it")
        chunk("agent_message_chunk", '{"a": ')
        chunk("agent_message_chunk", "1}")
        send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
    elif rid is not None:
        send({"jsonrpc": "2.0", "id": rid, "result": {}})
'''


@pytest.fixture
def fake_agy(tmp_path, monkeypatch):
    """Returns (make_llm(mode, model), read_log())."""
    server = tmp_path / "fake_agy.py"
    server.write_text(FAKE_SERVER, encoding="utf-8")
    log = tmp_path / "requests.jsonl"
    log.touch()
    monkeypatch.delenv("AGY_MODEL", raising=False)
    monkeypatch.delenv("AGY_THINKING", raising=False)

    def make(mode="ok", model=None):
        monkeypatch.setattr(agy, "agy_command", lambda: [sys.executable, str(server), mode, str(log)])
        return agy.AgyLLM(model)

    def read_log():
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]

    return make, read_log


def test_completion_uses_a_fresh_session_with_appended_instructions(fake_agy):
    make, read_log = fake_agy
    llm = make(model="gemini-4-neon")

    assert llm.complete("Be terse.", "hi") == '{"a": 1}'  # thoughts are not part of the answer
    assert llm.complete("Be terse.", "again") == '{"a": 1}'

    sent = read_log()
    methods = [m.get("method") for m in sent]
    assert methods.count("initialize") == 1  # one agy process for the instance
    assert methods.count("session/new") == 2 and methods.count("session/close") == 2
    new = next(m for m in sent if m.get("method") == "session/new")["params"]
    appended = new["_meta"]["antigravity"]["systemPrompt"]["append"]
    assert appended.startswith(agy.INSTRUCTIONS) and appended.endswith("Be terse.")
    model = next(m for m in sent if m.get("method") == "session/set_config_option")["params"]
    assert (model["configId"], model["value"]) == ("model", "gemini-4-neon")
    prompt = next(m for m in sent if m.get("method") == "session/prompt")["params"]["prompt"]
    assert prompt == [{"type": "text", "text": "hi"}]


def test_tool_permissions_are_denied_and_pre_tool_chatter_dropped(fake_agy):
    make, read_log = fake_agy
    assert make("tool").complete("s", "u") == '{"a": 1}'
    answer = next(m for m in read_log() if m.get("id") == 99)
    assert answer["result"]["outcome"] == {"outcome": "selected", "optionId": "no"}


def test_signed_out_agy_explains_how_to_sign_in(fake_agy):
    make, _ = fake_agy
    with pytest.raises(RuntimeError, match="tailor login gemini"):
        make("auth").complete("s", "u")


def test_unknown_model_lists_the_choices(fake_agy):
    make, _ = fake_agy
    with pytest.raises(RuntimeError, match="gemini-4-neon, gemini-4-carbon"):
        make(model="gemini-2.5-pro").complete("s", "u")
