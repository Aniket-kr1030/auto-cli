import json
from openharness.api.openai_client import _extract_text_tool_calls

def test_extract_xml_tool_call():
    raw_text = 'I will create the file now.\n<tool_call>{"name": "write_file", "input": {"path": "game.py", "content": "print(1)"}}</tool_call>'
    cleaned, tools = _extract_text_tool_calls(raw_text)
    assert len(tools) == 1
    assert tools[0]["name"] == "write_file"
    assert json.loads(tools[0]["arguments"]) == {"path": "game.py", "content": "print(1)"}
    assert "I will create the file now." in cleaned
    assert "<tool_call>" not in cleaned

def test_extract_markdown_json_tool_call():
    raw_text = 'Here is the plan:\n```json\n{"name": "bash", "arguments": {"command": "ls -l"}}\n```'
    cleaned, tools = _extract_text_tool_calls(raw_text)
    assert len(tools) == 1
    assert tools[0]["name"] == "bash"
    assert json.loads(tools[0]["arguments"]) == {"command": "ls -l"}
    assert "Here is the plan:" in cleaned
    assert "```json" not in cleaned

def test_no_tool_call_plain_text():
    raw_text = 'Hello, how can I help you today?'
    cleaned, tools = _extract_text_tool_calls(raw_text)
    assert len(tools) == 0
    assert cleaned == raw_text

def test_extract_code_block_with_filename():
    # Pattern 3 is gated: only fires when the local-model fallback is enabled.
    raw_text = 'Here is the game saved in "game.py":\n```python\nimport random\nprint("guess")\n```\nYou can run python game.py.'
    cleaned, tools = _extract_text_tool_calls(raw_text, allow_code_block_fallback=True)
    assert len(tools) == 1
    assert tools[0]["name"] == "write_file"
    args = json.loads(tools[0]["arguments"])
    assert args["path"] == "game.py"
    assert "import random" in args["content"]


def test_code_block_not_fabricated_when_fallback_disabled():
    # Default (cloud/native-tool-calling providers): a code block beside a
    # filename must NOT be turned into a write_file call.
    raw_text = 'Here is the game saved in "game.py":\n```python\nimport random\nprint("guess")\n```\nYou can run python game.py.'
    cleaned, tools = _extract_text_tool_calls(raw_text)
    assert tools == []
    assert cleaned == raw_text

