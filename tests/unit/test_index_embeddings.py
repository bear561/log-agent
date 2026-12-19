# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_index_embeddings.py
@Time    : 2026-12-19
@Author  : Xiong Jie
@Desc    : P3b 索引管线 embedding 测试：写入、脱敏截断、幂等、失败降级与清理
"""

from __future__ import annotations

from logagent.config import Settings
from logagent.repos.indexer.pipeline import RepoIndexer
from logagent.storage.models import (
    CodeChunk,
    CodeEmbedding,
    Repo,
    RepoCommit,
)


class RecordingEmbedder:
    def __init__(self, *, model: str = "fake-embed", dimensions: int = 4, fail: bool = False):
        self.model = model
        self.dimensions = dimensions
        self.fail = fail
        self.calls: list[list[str]] = []

    def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        if self.fail:
            raise RuntimeError("embedding endpoint down")
        return [[1.0] + [0.0] * (self.dimensions - 1) for _ in texts]


def _settings(tmp_path, **over) -> Settings:
    base = Settings(
        _env_file=None,
        repo_cache_dir=str(tmp_path / "cache"),
        git_timeout_seconds=20,
        embedding_provider="none",
    )
    return base.model_copy(update=over)


def _add_repo(session, repo_dir, *, tenant="t1", name="acme/demo") -> Repo:
    row = Repo(
        tenant_id=tenant,
        name=name,
        provider="generic",
        url=repo_dir.as_uri(),
    )
    session.add(row)
    session.commit()
    return row


def _fixture_repo(git_repo_factory):
    return git_repo_factory(
        [
            {
                "src/service.py": (
                    "class Charge:\n"
                    "    def pay(self, card):\n"
                    "        # contact a@b.com\n"
                    "        return card\n"
                ),
                "notes.txt": "plain notes about failure\n" * 5,
            }
        ]
    )


def test_index_generates_embeddings_and_redacts_before_sending(
    tmp_path, git_repo_factory, session_factory
):
    repo_dir, shas = _fixture_repo(git_repo_factory)
    embedder = RecordingEmbedder(dimensions=4)
    settings = _settings(tmp_path, embedding_batch_size=1)
    with session_factory() as session:
        repo = _add_repo(session, repo_dir)
        row = RepoIndexer(settings, embedder=embedder).index(
            session, tenant_id="t1", repo_id=repo.id, commit=shas[0]
        )
        assert row.status == "ready"
        chunks = session.query(CodeChunk).filter_by(repo_id=repo.id).all()
        embeddings = (
            session.query(CodeEmbedding).filter_by(repo_id=repo.id).all()
        )
        assert row.embedded_count == len(chunks) == len(embeddings) >= 2
        assert {item.chunk_id for item in embeddings} == {
            item.id for item in chunks
        }
        assert all(
            item.model == "fake-embed"
            and item.dimensions == 4
            and item.embedding == [1.0, 0.0, 0.0, 0.0]
            for item in embeddings
        )
        assert all(len(call) == 1 for call in embedder.calls)
        texts = [text for call in embedder.calls for text in call]
        assert len(texts) == len(chunks)
        assert any("[REDACTED:email]" in text for text in texts)
        assert all("a@b.com" not in text for text in texts)


def test_embedding_inputs_are_truncated_to_max_chars(
    tmp_path, git_repo_factory, session_factory
):
    repo_dir, shas = git_repo_factory(
        [{"src/long.py": "x = 1  # " + "long line " * 40 + "\n"}]
    )
    embedder = RecordingEmbedder(dimensions=4)
    settings = _settings(tmp_path, embedding_max_chars=12)
    with session_factory() as session:
        repo = _add_repo(session, repo_dir)
        row = RepoIndexer(settings, embedder=embedder).index(
            session, tenant_id="t1", repo_id=repo.id, commit=shas[0]
        )
        assert row.embedded_count >= 1
        texts = [text for call in embedder.calls for text in call]
        assert texts and all(0 < len(text) <= 12 for text in texts)


def test_reindex_replaces_embeddings_idempotently(
    tmp_path, git_repo_factory, session_factory
):
    repo_dir, shas = _fixture_repo(git_repo_factory)
    embedder = RecordingEmbedder(dimensions=4)
    settings = _settings(tmp_path)
    with session_factory() as session:
        repo = _add_repo(session, repo_dir)
        indexer = RepoIndexer(settings, embedder=embedder)
        first = indexer.index(
            session, tenant_id="t1", repo_id=repo.id, commit=shas[0][:8]
        )
        first_counts = (first.chunk_count, first.embedded_count)
        first_chunk_ids = {
            item.id
            for item in session.query(CodeChunk).filter_by(
                repo_id=repo.id
            )
        }
        second = indexer.index(
            session, tenant_id="t1", repo_id=repo.id, commit=shas[0]
        )
        assert (second.chunk_count, second.embedded_count) == first_counts
        assert second.embedded_count == second.chunk_count
        assert (
            session.query(CodeEmbedding).filter_by(repo_id=repo.id).count()
            == second.chunk_count
        )
        current_chunk_ids = {
            item.id
            for item in session.query(CodeChunk).filter_by(
                repo_id=repo.id
            )
        }
        embedding_chunk_ids = {
            item.chunk_id
            for item in session.query(CodeEmbedding).filter_by(
                repo_id=repo.id
            )
        }
        assert embedding_chunk_ids == current_chunk_ids
        assert not (first_chunk_ids & current_chunk_ids)


def test_embedding_failure_keeps_index_ready(
    tmp_path, git_repo_factory, session_factory
):
    repo_dir, shas = _fixture_repo(git_repo_factory)
    embedder = RecordingEmbedder(fail=True)
    settings = _settings(tmp_path)
    with session_factory() as session:
        repo = _add_repo(session, repo_dir)
        row = RepoIndexer(settings, embedder=embedder).index(
            session, tenant_id="t1", repo_id=repo.id, commit=shas[0]
        )
        assert row.status == "ready"
        assert row.chunk_count >= 1
        assert row.embedded_count == 0
        assert embedder.calls
        assert (
            session.query(CodeEmbedding).filter_by(repo_id=repo.id).count()
            == 0
        )


def test_embedding_timeout_only_skips_embeddings(
    tmp_path, git_repo_factory, session_factory
):
    repo_dir, shas = git_repo_factory(
        [{"src/main.py": "def f():\n    return 1\n"}]
    )
    embedder = RecordingEmbedder(dimensions=4)
    ticks = iter([0.0, 0.0, 999.0])
    settings = _settings(tmp_path, code_index_timeout_seconds=1)
    with session_factory() as session:
        repo = _add_repo(session, repo_dir)
        indexer = RepoIndexer(
            settings,
            embedder=embedder,
            monotonic=lambda: next(ticks, 999.0),
        )
        row = indexer.index(
            session, tenant_id="t1", repo_id=repo.id, commit=shas[0]
        )
        assert row.status == "ready"
        assert row.chunk_count >= 1
        assert row.embedded_count == 0
        assert embedder.calls == []


def test_prune_removes_embeddings_of_old_commits(
    tmp_path, git_repo_factory, session_factory
):
    commits = [
        {"app.py": f"def f{index}():\n    return {index}\n"}
        for index in range(4)
    ]
    repo_dir, shas = git_repo_factory(commits)
    embedder = RecordingEmbedder(dimensions=4)
    settings = _settings(tmp_path, code_index_keep_commits=2)
    with session_factory() as session:
        repo = _add_repo(session, repo_dir)
        indexer = RepoIndexer(settings, embedder=embedder)
        for sha in shas:
            indexer.index(
                session, tenant_id="t1", repo_id=repo.id, commit=sha
            )
        remaining = {
            row.commit
            for row in session.query(RepoCommit).filter_by(
                repo_id=repo.id
            )
        }
        assert remaining == {shas[2], shas[3]}
        embedding_commits = {
            row.commit
            for row in session.query(CodeEmbedding).filter_by(
                repo_id=repo.id
            )
        }
        assert embedding_commits == remaining
        chunk_commits = {
            row.commit
            for row in session.query(CodeChunk).filter_by(
                repo_id=repo.id
            )
        }
        assert chunk_commits == remaining


def test_default_settings_skip_embeddings(
    tmp_path, git_repo_factory, session_factory
):
    repo_dir, shas = _fixture_repo(git_repo_factory)
    settings = _settings(tmp_path)
    with session_factory() as session:
        repo = _add_repo(session, repo_dir)
        row = RepoIndexer(settings).index(
            session, tenant_id="t1", repo_id=repo.id, commit=shas[0]
        )
        assert row.status == "ready"
        assert row.embedded_count == 0
        assert (
            session.query(CodeEmbedding).filter_by(repo_id=repo.id).count()
            == 0
        )
