"""LLM client wrapper (local OpenAI-compatible or C-DAC Gemma) and deterministic MockLLM."""

from kintsugi_qa.llm.client import LLMClient, LLMResponse, MockLLM, OpenAICompatLLM

__all__ = ["LLMClient", "LLMResponse", "MockLLM", "OpenAICompatLLM"]
