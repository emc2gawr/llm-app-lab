"""`capabilities_for`：协议能力位保守、未知协议有兜底。"""

from __future__ import annotations

from lab.providers.capabilities import DEFAULT_CAPABILITIES, capabilities_for


def test_openai_chat_declares_tools_and_streaming() -> None:
    caps = capabilities_for("openai-chat")

    assert caps.streaming is True
    assert caps.tools is True
    assert caps.usage is True
    # 视觉/思考是模型层的事，协议层不猜
    assert caps.vision is False
    assert caps.reasoning is False


def test_anthropic_declares_reasoning() -> None:
    assert capabilities_for("anthropic-messages").reasoning is True


def test_unknown_protocol_falls_back_to_default() -> None:
    assert capabilities_for("no-such-protocol") is DEFAULT_CAPABILITIES
