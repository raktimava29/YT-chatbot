import pytest

from core.errors import DependencyUnavailableError

from langchain_core.documents import Document

from services import rag

UNAVAILABLE_MESSAGE = (
    "This information is not available in the video transcript."
)


@pytest.fixture
def sample_document():
    return Document(
        page_content="Micrograd is an autograd engine.",
        metadata={
            "video_id": "VMj-3S1tku0",
            "chunk_id": "VMj-3S1tku0-1",
            "start_time": 40.64,
            "end_time": 103.28,
            "language": "en",
        },
    )


def test_no_retrieved_documents(monkeypatch):
    monkeypatch.setattr(
        rag,
        "retrieve_and_rerank",
        lambda **kwargs: [],
    )

    result = rag.ask_video(
        video_id="VMj-3S1tku0",
        question="What is micrograd?",
    )

    assert result["answer"] == UNAVAILABLE_MESSAGE
    assert result["sources"] == []


def test_low_reranker_score(monkeypatch, sample_document):
    monkeypatch.setattr(
        rag,
        "retrieve_and_rerank",
        lambda **kwargs: [
            (sample_document, -6.0)
        ],
    )

    result = rag.ask_video(
        video_id="VMj-3S1tku0",
        question="What is nuclear fusion?",
    )

    assert result["answer"] == UNAVAILABLE_MESSAGE
    assert result["sources"] == []


def test_relevant_documents(monkeypatch, sample_document):
    expected_answer = (
        "Micrograd is an autograd engine that implements backpropagation."
    )

    monkeypatch.setattr(
        rag,
        "retrieve_and_rerank",
        lambda **kwargs: [
            (sample_document, 5.2051)
        ],
    )

    class MockRAGChain:
        def invoke(self, inputs):
            assert inputs["question"] == "What is micrograd?"
            assert "[00:00:40 - 00:01:43]" in inputs["context"]
            assert "Micrograd is an autograd engine." in inputs["context"]

            return expected_answer

    monkeypatch.setattr(
        rag,
        "answer_chain",
        MockRAGChain(),
    )

    result = rag.ask_video(
        video_id="VMj-3S1tku0",
        question="What is micrograd?",
    )

    assert result["answer"] == expected_answer
    assert len(result["sources"]) == 1

    source = result["sources"][0]

    assert source["chunk_id"] == "VMj-3S1tku0-1"
    assert source["score"] == 5.2051
    assert source["start_time"] == 40.64
    assert source["end_time"] == 103.28

    assert source["youtube_url"] == (
        "https://www.youtube.com/watch?v=VMj-3S1tku0&t=40s"
    )


def test_source_metadata_without_timestamps(monkeypatch):
    document = Document(
        page_content="Micrograd implements backpropagation.",
        metadata={
            "video_id": "VMj-3S1tku0",
            "chunk_id": "VMj-3S1tku0-2",
        },
    )

    monkeypatch.setattr(
        rag,
        "retrieve_and_rerank",
        lambda **kwargs: [
            (document, 2.5)
        ],
    )

    class MockRAGChain:
        def invoke(self, inputs):
            assert "[Timestamp unavailable]" in inputs["context"]
            return "Micrograd implements backpropagation."

    monkeypatch.setattr(
        rag,
        "answer_chain",
        MockRAGChain(),
    )

    result = rag.ask_video(
        video_id="VMj-3S1tku0",
        question="What does micrograd implement?",
    )

    assert result["answer"] == (
        "Micrograd implements backpropagation."
    )

    source = result["sources"][0]

    assert source["start_time"] is None
    assert source["end_time"] is None
    assert "youtube_url" not in source

def test_groq_generation_failure(monkeypatch, sample_document):
    monkeypatch.setattr(
        rag,
        "retrieve_and_rerank",
        lambda **kwargs: [
            (sample_document, 5.0)
        ],
    )

    class MockRAGChain:
        def invoke(self, inputs):
            raise RuntimeError("Groq API failure")

    monkeypatch.setattr(
        rag,
        "answer_chain",
        MockRAGChain(),
    )

    with pytest.raises(DependencyUnavailableError):
        rag.ask_video(
            video_id="VMj-3S1tku0",
            question="What is micrograd?",
        )

def test_format_timestamp():
    assert rag.format_timestamp(40.64) == "00:00:40"
    assert rag.format_timestamp(189.36) == "00:03:09"
    assert rag.format_timestamp(3600) == "01:00:00"
    assert rag.format_timestamp(8077.28) == "02:14:37"

def test_followup_query_rewriting_uses_recent_history(monkeypatch):
    class MockRewriteChain:
        def invoke(self, inputs):
            assert "USER: Explain reranking." in inputs["history"]
            assert inputs["question"] == "Give me an example of that."
            return "Give an example of reranking in a RAG retrieval pipeline."

    monkeypatch.setattr(rag, "rewrite_chain", MockRewriteChain())
    rewritten = rag.rewrite_follow_up(
        "Give me an example of that.",
        [{"role": "user", "content": "Explain reranking."}],
    )
    assert rewritten == "Give an example of reranking in a RAG retrieval pipeline."


def test_standalone_question_skips_rewriting(monkeypatch):
    class MockRewriteChain:
        def invoke(self, inputs):
            raise AssertionError("No history means no rewrite call")

    monkeypatch.setattr(rag, "rewrite_chain", MockRewriteChain())
    assert rag.rewrite_follow_up("What is micrograd?", []) == "What is micrograd?"


def test_rewrite_failure_falls_back_to_original_question(monkeypatch):
    class MockRewriteChain:
        def invoke(self, inputs):
            raise RuntimeError("rewriter unavailable")

    monkeypatch.setattr(rag, "rewrite_chain", MockRewriteChain())
    question = "Give me an example of that."
    assert rag.rewrite_follow_up(question, [{"role": "user", "content": "Explain reranking."}]) == question


def test_history_is_bounded_to_six_messages():
    history = [
        {"role": "user", "content": f"turn {i}"}
        for i in range(9)
    ]

    formatted = rag.format_history(history)

    assert "turn 0" not in formatted
    assert "turn 2" not in formatted
    assert "turn 3" in formatted
    assert "turn 8" in formatted
    assert formatted.count("USER:") == 6


def test_contextual_question_retrieves_with_rewritten_query(monkeypatch, sample_document):
    seen = {}

    class MockRewriteChain:
        def invoke(self, inputs):
            return "Explain reranking with a concrete RAG example"

    class MockAnswerChain:
        def invoke(self, inputs):
            assert inputs["question"] == "Give me an example of that."
            assert "USER: Explain reranking." in inputs["history"]
            return "Reranking orders retrieved chunks by relevance."

    def mock_retrieve(**kwargs):
        seen.update(kwargs)
        return [(sample_document, 4.2)]

    monkeypatch.setattr(rag, "rewrite_chain", MockRewriteChain())
    monkeypatch.setattr(rag, "answer_chain", MockAnswerChain())
    monkeypatch.setattr(rag, "retrieve_and_rerank", mock_retrieve)

    result = rag.ask_video(
        video_id="VMj-3S1tku0",
        question="Give me an example of that.",
        session_id="session-1",
        history=[{"role": "user", "content": "Explain reranking."}],
    )

    assert seen["query"] == "Explain reranking with a concrete RAG example"
    assert result["rewritten_query"] == seen["query"]
    assert result["session_id"] == "session-1"


def test_baseline_mode_skips_rewriting(monkeypatch, sample_document):
    seen = {}

    class MockAnswerChain:
        def invoke(self, inputs):
            return "Grounded answer"

    def mock_retrieve(**kwargs):
        seen.update(kwargs)
        return [(sample_document, 3.0)]

    monkeypatch.setattr(rag, "retrieve_and_rerank", mock_retrieve)
    monkeypatch.setattr(rag, "answer_chain", MockAnswerChain())
    result = rag.ask_video(
        video_id="VMj-3S1tku0",
        question="Give me an example of that.",
        history=[{"role": "user", "content": "Explain reranking."}],
        contextual=False,
    )
    assert seen["query"] == "Give me an example of that."
    assert result["rewritten_query"] == "Give me an example of that."
