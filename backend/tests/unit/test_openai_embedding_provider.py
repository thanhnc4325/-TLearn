"""Unit tests for OpenAIEmbeddingProvider — the openai AsyncOpenAI client is
always mocked here; no real network calls are made."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.services.ai.openai_embedding_provider import (
    OUTPUT_DIMENSIONS,
    OpenAIEmbeddingConfigError,
    OpenAIEmbeddingProvider,
)


class _FakeEmbeddingItem:
    def __init__(self, values: list[float]) -> None:
        self.embedding = values


class _FakeEmbeddingResponse:
    def __init__(self, vectors: list[list[float]]) -> None:
        self.data = [_FakeEmbeddingItem(v) for v in vectors]


def _mock_client_returning(vectors: list[list[float]]) -> MagicMock:
    client = MagicMock()
    client.embeddings.create = AsyncMock(return_value=_FakeEmbeddingResponse(vectors))
    return client


def _make_provider(client: MagicMock) -> OpenAIEmbeddingProvider:
    with patch(
        "app.services.ai.openai_embedding_provider.AsyncOpenAI", return_value=client
    ):
        return OpenAIEmbeddingProvider(api_key="fake-key", model="text-embedding-3-small")


def _vector(nonzero_prefix: list[float]) -> list[float]:
    """A full-length (OUTPUT_DIMENSIONS) vector padded with zeros — OpenAI
    returns already-normalized vectors, no padding/normalization needed
    by the provider itself, this is just a convenient fixture shape."""
    return nonzero_prefix + [0.0] * (OUTPUT_DIMENSIONS - len(nonzero_prefix))


# --- missing API key handling -------------------------------------------------------


def test_raises_clear_error_without_api_key() -> None:
    with pytest.raises(OpenAIEmbeddingConfigError, match="OPENAI_API_KEY"):
        OpenAIEmbeddingProvider(api_key="", model="text-embedding-3-small")


def test_constructs_client_only_with_api_key_present() -> None:
    client = _mock_client_returning([])
    with patch(
        "app.services.ai.openai_embedding_provider.AsyncOpenAI", return_value=client
    ) as ctor:
        OpenAIEmbeddingProvider(api_key="fake-key", model="text-embedding-3-small")
    ctor.assert_called_once_with(api_key="fake-key")


# --- successful embedding generation / dimension ----------------------------------


async def test_embed_documents_returns_correct_dimension() -> None:
    client = _mock_client_returning([_vector([0.1, 0.2])])
    provider = _make_provider(client)

    result = await provider.embed_documents(["some chunk text"])

    assert len(result) == 1
    assert len(result[0]) == OUTPUT_DIMENSIONS


async def test_embed_query_returns_correct_dimension() -> None:
    client = _mock_client_returning([_vector([0.3, 0.4])])
    provider = _make_provider(client)

    result = await provider.embed_query("what is a blocker?")

    assert len(result) == OUTPUT_DIMENSIONS


async def test_embed_documents_does_not_mutate_values() -> None:
    """OpenAI's embeddings are already unit-length — unlike the previous
    Gemini provider, no manual normalization step should alter the values."""
    client = _mock_client_returning([_vector([0.6, 0.8])])
    provider = _make_provider(client)

    [vector] = await provider.embed_documents(["some chunk text"])

    assert vector[0] == pytest.approx(0.6)
    assert vector[1] == pytest.approx(0.8)


# --- request shape: dimensions param, no task_type ---------------------------------


async def test_requests_output_dimensions_1536() -> None:
    client = _mock_client_returning([_vector([0.1])])
    provider = _make_provider(client)

    await provider.embed_documents(["chunk text"])

    _, kwargs = client.embeddings.create.call_args
    assert kwargs["dimensions"] == 1536


async def test_document_and_query_use_same_model_and_no_task_type() -> None:
    client = _mock_client_returning([_vector([0.1])])
    provider = _make_provider(client)

    await provider.embed_documents(["chunk text"])
    doc_kwargs = client.embeddings.create.call_args.kwargs

    await provider.embed_query("a question")
    query_kwargs = client.embeddings.create.call_args.kwargs

    assert doc_kwargs["model"] == query_kwargs["model"] == "text-embedding-3-small"
    # OpenAI's embeddings API has no task_type distinction (unlike Gemini).
    assert "task_type" not in doc_kwargs
    assert "task_type" not in query_kwargs


# --- batching / empty input ----------------------------------------------------------


async def test_empty_document_list_short_circuits_without_calling_api() -> None:
    client = _mock_client_returning([])
    provider = _make_provider(client)

    result = await provider.embed_documents([])

    assert result == []
    client.embeddings.create.assert_not_called()


async def test_multiple_documents_embedded_in_one_batch_call() -> None:
    client = _mock_client_returning([_vector([1.0]), _vector([0.0, 1.0])])
    provider = _make_provider(client)

    result = await provider.embed_documents(["chunk one", "chunk two"])

    assert len(result) == 2
    client.embeddings.create.assert_awaited_once()
    _, kwargs = client.embeddings.create.call_args
    assert kwargs["input"] == ["chunk one", "chunk two"]


# --- error handling -------------------------------------------------------------------


async def test_api_error_propagates_to_caller() -> None:
    client = MagicMock()
    client.embeddings.create = AsyncMock(
        side_effect=RuntimeError("simulated OpenAI 429: rate limit exceeded")
    )
    provider = _make_provider(client)

    with pytest.raises(RuntimeError, match="simulated OpenAI 429"):
        await provider.embed_documents(["chunk text"])


async def test_query_api_error_propagates_to_caller() -> None:
    client = MagicMock()
    client.embeddings.create = AsyncMock(side_effect=RuntimeError("simulated failure"))
    provider = _make_provider(client)

    with pytest.raises(RuntimeError, match="simulated failure"):
        await provider.embed_query("a question")


async def test_raises_when_response_has_no_data() -> None:
    client = _mock_client_returning([])
    client.embeddings.create = AsyncMock(return_value=_FakeEmbeddingResponse([]))
    # Non-empty input but the (mocked) API returned no data — should not
    # silently return an empty/short list.
    provider = _make_provider(client)

    with pytest.raises(ValueError, match="no embedding data"):
        await provider.embed_documents(["chunk text"])
