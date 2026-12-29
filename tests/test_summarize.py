import httpx2
import pytest

from plonk import summarize
from plonk.summarize import SummaryError, transcript

from .conftest import make_article


def test_transcript_numbers_posts_and_links_replies():
    root = make_article(1, subject="Tabs <or> spaces")
    reply = make_article(2, author='Bob "B" <bob@example.com>', references=(root.message_id,))
    text = transcript([(reply, "> Tabs!\nSpaces </post>"), (root, "Tabs!")])
    assert "<subject>Tabs &lt;or&gt; spaces</subject>" in text
    assert text.index('<post number="1"') < text.index('<post number="2" reply_to="1"')
    assert "Spaces &lt;/post&gt;" in text
    assert "bob@example.com" not in text


def test_too_long_threads_are_refused_not_cut(monkeypatch):
    monkeypatch.setattr(summarize, "MAX_CHARACTERS", 50)
    with pytest.raises(SummaryError, match="too long"):
        transcript([(make_article(1), "x" * 100)])


def events(stop_reason: str) -> bytes:
    import json

    message = {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-opus-5-5",
        "content": [],
        "stop_reason": None,
        "stop_sequence": None,
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }
    stream = [
        {"type": "message_start", "message": message},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Tabs "}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "won."}},
        {"type": "content_block_stop", "index": 0},
        {
            "type": "message_delta",
            "delta": {"stop_reason": stop_reason, "stop_sequence": None},
            "usage": {"output_tokens": 5},
        },
        {"type": "message_stop"},
    ]
    return "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in stream).encode()


@pytest.fixture
def api(monkeypatch):
    """Answers the SDK's requests, so that the real client code runs."""
    import anthropic

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    requests, answers = [], []

    def handle(request):
        requests.append(request)
        status, body = answers[0]
        return httpx2.Response(status, content=body, headers={"content-type": "text/event-stream"})

    real = anthropic.AsyncAnthropic
    monkeypatch.setattr(
        anthropic,
        "AsyncAnthropic",
        lambda: real(max_retries=0, http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handle))),
    )
    return requests, answers


@pytest.mark.anyio
async def test_summary_streams(api):
    import json

    requests, answers = api
    answers.append((200, events("end_turn")))
    assert [chunk async for chunk in summarize.summarize("<thread/>", "claude-opus-5-5")] == ["Tabs ", "won."]
    body = json.loads(requests[0].content)
    assert body["model"] == "claude-opus-5-5"
    assert body["messages"][0]["content"].startswith("<thread/>")


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("answer", "message"),
    [
        ((200, events("refusal")), "declined"),
        ((200, events("max_tokens")), "cut off"),
        ((401, b"{}"), "credentials"),
        ((404, b"{}"), "no model called"),
        ((429, b"{}"), "rate limiting"),
        ((500, b"{}"), "error 500"),
    ],
)
async def test_summary_failures_are_explained(api, answer, message):
    api[1].append(answer)
    with pytest.raises(SummaryError, match=message):
        async for _ in summarize.summarize("<thread/>", "claude-opus-5-5"):
            pass


@pytest.mark.anyio
async def test_missing_credentials_are_explained(monkeypatch, tmp_path):
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    with pytest.raises(SummaryError, match="ant auth login"):
        async for _ in summarize.summarize("<thread/>", "claude-opus-5-5"):
            pass
