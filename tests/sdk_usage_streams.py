"""Recorded provider stream shapes shared by the SDK usage tests (no pytest import)."""
import json

OPENAI = "https://api.openai.com/v1/chat/completions"
RESPONSES = "https://api.openai.com/v1/responses"
ANTHROPIC = "https://api.anthropic.com/v1/messages"


def sse(*objects, done=True):
    out = b"".join(b"data: " + json.dumps(o).encode() + b"\n\n" for o in objects)
    return out + (b"data: [DONE]\n\n" if done else b"")


CHAT_STREAM = sse(
    {"model": "gpt-4o-mini", "choices": [{"delta": {"content": "Hel"}}]},
    {"model": "gpt-4o-mini", "choices": [{"delta": {"content": "lo"}}]},
    {"model": "gpt-4o-mini", "choices": [], "usage": {
        "prompt_tokens": 120, "completion_tokens": 30,
        "prompt_tokens_details": {"cached_tokens": 100}}},
)
CHAT_STREAM_NO_USAGE = sse(
    {"model": "gpt-4o-mini", "choices": [{"delta": {"content": "Hi"}}]})
RESPONSES_STREAM = sse(
    {"type": "response.output_text.delta", "delta": "Hi"},
    {"type": "response.completed", "response": {"model": "gpt-4o-mini", "usage": {
        "input_tokens": 200, "output_tokens": 40,
        "output_tokens_details": {"reasoning_tokens": 16}}}},
    done=False,
)
ANTHROPIC_STREAM = sse(
    {"type": "message_start", "message": {"model": "claude-sonnet-4-5", "usage": {
        "input_tokens": 50, "output_tokens": 1,
        "cache_read_input_tokens": 4000, "cache_creation_input_tokens": 300}}},
    {"type": "content_block_delta", "delta": {"text": "Hi"}},
    {"type": "message_delta", "usage": {"output_tokens": 77}},
    {"type": "message_stop"},
    done=False,
)


def pieces(data, size=7):
    return [data[i:i + size] for i in range(0, len(data), size)]
