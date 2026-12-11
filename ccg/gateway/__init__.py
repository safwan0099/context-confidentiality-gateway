"""The confidentiality gateway: an OpenAI- and Anthropic-compatible proxy that decides, per request,
whether content may leave the trust boundary and in what form."""
from .app import create_app

__all__ = ["create_app"]
