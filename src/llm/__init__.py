"""
LLM client module for OpenAI-compatible API integration.
"""

from .client import LLMClient, LLMError, create_client, create_tutor_client

__all__ = ["LLMClient", "LLMError", "create_client", "create_tutor_client"]
