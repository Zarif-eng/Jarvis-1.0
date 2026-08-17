"""Provider construction."""

from .base import Provider, ProviderError, Reply, ToolCall


def build(config):
    """Construct the provider named by the config."""
    kind = (config.provider or "").strip().lower()

    if kind == "ollama":
        from .ollama_provider import OllamaProvider

        return OllamaProvider(
            host=config.ollama_host,
            model=config.ollama_model,
            think=getattr(config, "ollama_think", False),
            keep_alive=getattr(config, "ollama_keep_alive", None),
        )

    if kind == "anthropic":
        from .anthropic_provider import AnthropicProvider

        return AnthropicProvider(model=config.anthropic_model)

    if kind == "scripted":
        raise ProviderError(
            "The scripted provider is for tests; construct it directly with a script."
        )

    raise ProviderError(
        "Unknown provider '{}'. Set JARVIS_PROVIDER to ollama or anthropic.".format(kind)
    )


__all__ = ["Provider", "ProviderError", "Reply", "ToolCall", "build"]
