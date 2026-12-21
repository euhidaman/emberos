"""Compatibility client backed by the verified, owned model runtime."""
from emberos.bitnet_manager import BitNetManager
from emberos.config import load_config


class LLMClient:
    """Use the same local model trust and lifecycle checks as the agent."""

    def __init__(self, host=None, port=None, temperature=None, max_tokens=None, timeout=None):
        config = load_config()
        for field, value in (("server_host", host), ("server_port", port),
                             ("temperature", temperature), ("max_tokens", max_tokens),
                             ("model_timeout_seconds", timeout)):
            if value is not None:
                setattr(config, field, value)
        self.runtime = BitNetManager(config)

    @property
    def cancelled(self):
        return self.runtime.cancelled

    @cancelled.setter
    def cancelled(self, callback):
        self.runtime.cancelled = callback

    def complete(self, messages, **kwargs):
        return self.runtime.complete(messages, **kwargs)

    def chat(self, messages, temperature=None, max_tokens=None):
        return self.runtime.chat(messages, temperature=temperature, max_tokens=max_tokens)

    def stream_chat(self, messages, temperature=None, max_tokens=None):
        # Deliver only a complete validated response from the owned process.
        yield self.chat(messages, temperature=temperature, max_tokens=max_tokens)

    def health_check(self):
        return self.runtime.get_server_status() == "running"
