# -*- coding: utf-8 -*-
"""
@File    : src/logagent/tools/code_tools.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : 代码情报工具：堆栈解析定位、代码检索、符号查询与源码读取（只读+降级）
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from typing import Any

import structlog
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import or_
from sqlalchemy.orm import Session

from logagent.catalog.deploy_resolver import get_service_entry, resolve_deploy
from logagent.catalog.models import ServiceEntry
from logagent.llm.redact import redact
from logagent.models.code import DeployRef, GrepMatch, StackFrame
from logagent.models.incident import Evidence, EvidenceKind
from logagent.observability.metrics import STACKTRACE_PARSES
from logagent.repos.base import RepoError
from logagent.repos.indexer.search import build_code_search
from logagent.repos.stacktrace import parse_stacktrace
from logagent.storage.models import (
    CodeChunk,
    CodeSymbol,
    Repo,
    RepoCommit,
    Service,
)
from logagent.tools.base import Tool, ToolContext, ToolResult
from logagent.utils.time import ensure_utc

logger = structlog.get_logger(__name__)

UNTRUSTED_OPEN = "<untrusted_code_data>"
UNTRUSTED_CLOSE = "</untrusted_code_data>"
_COMMIT_HEX_RE = re.compile(r"^[0-9a-f]{7,40}$")
_FRAME_LANGUAGE_COMPAT: dict[str, set[str]] = {
    "java": {"java"},
    "python": {"python"},
    "go": {"go"},
    "node": {"node", "typescript", "javascript"},
}


# ---- 参数模型 ----


class ResolveStacktraceArgs(BaseModel):
    stacktrace: str = Field(min_length=1, max_length=50_000)
    service: str = Field(min_length=1, max_length=255)
    env: str = Field(default="prod", pattern=r"^[a-z0-9][a-z0-9_-]{0,31}$")


class CodeSearchArgs(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    repo: str | None = None
    commit: str | None = None
    language: str | None = None
    limit: int = Field(default=10, ge=1, le=10)


class SymbolLookupArgs(BaseModel):
    fqname: str = Field(min_length=1, max_length=512)
    repo: str = Field(min_length=1, max_length=255)
    commit: str | None = None


class ReadCodeArgs(BaseModel):
    repo: str = Field(min_length=1, max_length=255)
    commit: str = Field(
        min_length=7, max_length=40, pattern=r"^[0-9a-fA-F]{7,40}$"
    )
    path: str = Field(min_length=1, max_length=1024)
    start: int = Field(default=1, ge=1)
    end: int | None = Field(default=None, ge=1)


# ---- 通用结果与格式 helper ----


def _untrusted(lines: list[str]) -> str:
    return f"{UNTRUSTED_OPEN}\n" + "\n".join(lines) + f"\n{UNTRUSTED_CLOSE}"


def _no_code(_ctx: ToolContext) -> ToolResult:
    return ToolResult(
        ok=True,
        degraded=True,
        reason="code_not_configured",
        content="代码情报未配置",
    )


def _degraded(reason: str, text: str) -> ToolResult:
    return ToolResult(ok=True, degraded=True, reason=reason, content=text)


def _display_text(text: str, max_chars: int = 300) -> str:
    return " ".join(redact(text).split())[:max_chars]


def _indexed_key(row: RepoCommit) -> tuple[int, float, str]:
    if row.indexed_at is None:
        return (0, 0.0, row.commit)
    return (1, ensure_utc(row.indexed_at).timestamp(), row.commit)


def _tenant_repo(
    session: Session, tenant_id: str, name_or_id: str
) -> Repo | None:
    return (
        session.query(Repo)
        .filter(
            Repo.tenant_id == tenant_id,
            or_(Repo.id == name_or_id, Repo.name == name_or_id),
        )
        .first()
    )


def _ready_rows(
    session: Session, tenant_id: str, repo_id: str
) -> list[RepoCommit]:
    return (
        session.query(RepoCommit)
        .filter(
            RepoCommit.tenant_id == tenant_id,
            RepoCommit.repo_id == repo_id,
            RepoCommit.status == "ready",
        )
        .all()
    )


def _ready_commit_for(
    session: Session, tenant_id: str, repo_id: str, deploy_commit: str
) -> RepoCommit | None:
    prefix = deploy_commit.lower()
    matches = [
        row
        for row in _ready_rows(session, tenant_id, repo_id)
        if row.commit.lower().startswith(prefix)
    ]
    return max(matches, key=_indexed_key) if matches else None


def _latest_ready(
    session: Session, tenant_id: str, repo_id: str
) -> RepoCommit | None:
    rows = _ready_rows(session, tenant_id, repo_id)
    return max(rows, key=_indexed_key) if rows else None


def _find_ready_matching(
    session: Session, tenant_id: str, repo_id: str, commit: str
) -> RepoCommit | None:
    target = commit.lower()
    rows = _ready_rows(session, tenant_id, repo_id)
    exact = next(
        (row for row in rows if row.commit.lower() == target), None
    )
    if exact is not None:
        return exact
    matches = [
        row
        for row in rows
        if row.commit.lower().startswith(target)
        or target.startswith(row.commit.lower())
    ]
    return max(matches, key=_indexed_key) if matches else None


async def _enqueue_safely(
    ctx: ToolContext, tenant_id: str, repo_id: str, commit: str
) -> None:
    if ctx.code is None:
        return
    try:
        await ctx.code.enqueue(tenant_id, repo_id, commit)
    except Exception as exc:
        logger.warning(
            "code.index_enqueue_failed",
            repo_id=repo_id,
            error_type=type(exc).__name__,
        )


def _env_priority(env: str) -> tuple[int, str]:
    if env == "prod":
        return (0, "")
    return (1, env)


def _deploy_commits_for_repo(
    session: Session, tenant_id: str, repo: Repo
) -> list[tuple[str, str]]:
    services = (
        session.query(Service)
        .filter(
            Service.tenant_id == tenant_id, Service.is_active.is_(True)
        )
        .all()
    )
    found: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for service in services:
        try:
            entry = ServiceEntry.model_validate(service.entry)
        except ValidationError:
            continue
        if not any(
            repo_entry.provider == repo.provider
            and repo_entry.project == repo.name
            for repo_entry in entry.repos
        ):
            continue
        for env, deploy in entry.deploys.items():
            key = (env, deploy.commit.lower())
            if key in seen:
                continue
            seen.add(key)
            found.append(key)
    found.sort(key=lambda item: (_env_priority(item[0]), item[1]))
    return found


# ---- 堆栈解析与符号匹配 ----


def _language_compatible(
    frame_language: str, repo_language: str | None
) -> bool:
    if not repo_language:
        return True
    return repo_language.lower() in _FRAME_LANGUAGE_COMPAT.get(
        frame_language, {frame_language.lower()}
    )


def _prefix_matches(path_hint: str | None, prefix: str) -> bool:
    if path_hint is None:
        return True
    normalized_prefix = (prefix or "").strip("/")
    if not normalized_prefix:
        return True
    path = path_hint.replace("\\", "/")
    return (
        path.endswith(normalized_prefix)
        or f"/{normalized_prefix}/" in path
        or path.startswith(normalized_prefix + "/")
    )


def _path_matches(path: str, path_hint: str | None) -> bool:
    if not path_hint:
        return False
    hint = path_hint.replace("\\", "/").strip()
    if not hint:
        return False
    candidate = path.replace("\\", "/").strip()
    if candidate == hint:
        return True
    if candidate.endswith("/" + hint.lstrip("/")):
        return True
    if hint.endswith("/" + candidate.lstrip("/")):
        return True
    return False


def _symbol_matches(symbol: str, hint: str | None) -> bool:
    if not hint:
        return False
    stripped = hint.strip()
    if not stripped:
        return False
    if symbol == stripped or symbol.endswith("." + stripped):
        return True
    short_hint = stripped.rsplit(".", 1)[-1]
    return symbol == short_hint or symbol.endswith("." + short_hint)


def _chunks_for_hint(
    session: Session,
    tenant_id: str,
    repo_id: str,
    commit: str,
    path_hint: str,
) -> list[CodeChunk]:
    query = session.query(CodeChunk).filter(
        CodeChunk.tenant_id == tenant_id,
        CodeChunk.repo_id == repo_id,
        CodeChunk.commit == commit,
    )
    normalized = path_hint.replace("\\", "/").rstrip("/")
    basename = normalized.rsplit("/", 1)[-1] if normalized else ""
    if basename:
        query = query.filter(CodeChunk.path.endswith(basename))
    rows = query.order_by(CodeChunk.start_line).all()
    return [row for row in rows if _path_matches(row.path, path_hint)]


def _chunk_for_path_line(
    session: Session,
    tenant_id: str,
    repo_id: str,
    commit: str,
    path: str,
    line: int,
) -> CodeChunk | None:
    rows = (
        session.query(CodeChunk)
        .filter(
            CodeChunk.tenant_id == tenant_id,
            CodeChunk.repo_id == repo_id,
            CodeChunk.commit == commit,
            CodeChunk.path == path,
        )
        .order_by(CodeChunk.start_line)
        .all()
    )
    for row in rows:
        if row.start_line <= line <= row.end_line:
            return row
    if not rows:
        return None
    return min(rows, key=lambda row: abs(row.start_line - line))


@dataclass
class _FrameOutcome:
    hit: bool = False
    version_mismatch: bool = False
    missing_index: bool = False
    repo_name: str | None = None
    commit: str | None = None
    path: str | None = None
    line: int | None = None
    symbol: str | None = None
    excerpt: str | None = None


def _match_in_repo(
    session: Session,
    tenant_id: str,
    repo_row: Repo,
    commit: str,
    frame: StackFrame,
) -> _FrameOutcome | None:
    symbols = (
        session.query(CodeSymbol)
        .filter(
            CodeSymbol.tenant_id == tenant_id,
            CodeSymbol.repo_id == repo_row.id,
            CodeSymbol.commit == commit,
        )
        .all()
    )
    candidates: list[tuple[int, int, CodeSymbol]] = []
    for sym in symbols:
        if frame.path_hint and not _path_matches(sym.path, frame.path_hint):
            continue
        line_in = (
            frame.line is not None
            and sym.start_line <= frame.line <= sym.end_line
        )
        matched = _symbol_matches(sym.symbol, frame.symbol_hint)
        if line_in and (not frame.symbol_hint or matched):
            rank = 0
        elif line_in:
            rank = 1
        elif frame.symbol_hint and matched:
            rank = 2
        else:
            continue
        exact_path_rank = (
            0
            if frame.path_hint
            and sym.path == frame.path_hint.replace("\\", "/").lstrip("/")
            else 1
        )
        candidates.append((rank, exact_path_rank, sym))
    if candidates:
        candidates.sort(
            key=lambda item: (
                item[0],
                item[1],
                item[2].path,
                item[2].start_line,
            )
        )
        rank, _exact, sym = candidates[0]
        version_mismatch = rank == 2
        line_value = (
            frame.line
            if rank in (0, 1) and frame.line is not None
            else sym.start_line
        )
        chunk = _chunk_for_path_line(
            session,
            tenant_id,
            repo_row.id,
            commit,
            sym.path,
            line_value,
        )
        excerpt = (
            redact(chunk.content)[:1200]
            if chunk is not None
            else redact(sym.signature)[:1200]
        )
        return _FrameOutcome(
            hit=True,
            version_mismatch=version_mismatch,
            repo_name=repo_row.name,
            commit=commit,
            path=sym.path,
            line=line_value,
            symbol=sym.symbol,
            excerpt=excerpt,
        )
    if frame.path_hint:
        chunks = _chunks_for_hint(
            session, tenant_id, repo_row.id, commit, frame.path_hint
        )
        if chunks:
            chunk = chunks[0]
            line_value = (
                frame.line if frame.line is not None else chunk.start_line
            )
            return _FrameOutcome(
                hit=True,
                version_mismatch=True,
                repo_name=repo_row.name,
                commit=commit,
                path=chunk.path,
                line=line_value,
                symbol=None,
                excerpt=redact(chunk.content)[:1200],
            )
    return None


def _lookup_frames(
    session: Session,
    tenant_id: str,
    frames: list[StackFrame],
    deploy: DeployRef,
    entry: ServiceEntry,
) -> tuple[list[_FrameOutcome], list[tuple[str, str]]]:
    outcomes: list[_FrameOutcome] = []
    pending: list[tuple[str, str]] = []
    for frame in frames:
        eligible = []
        others = []
        for repo_entry in entry.repos:
            language_ok = _language_compatible(
                frame.language, repo_entry.language
            )
            prefix_ok = _prefix_matches(
                frame.path_hint, repo_entry.path_prefix
            )
            if language_ok and prefix_ok:
                eligible.append(repo_entry)
            else:
                others.append(repo_entry)
        ordered = []
        seen: set[tuple[str, str]] = set()
        for repo_entry in [*eligible, *others]:
            key = (repo_entry.provider, repo_entry.project)
            if key in seen:
                continue
            seen.add(key)
            ordered.append(repo_entry)
        candidates = ordered[:3]

        hit_outcome: _FrameOutcome | None = None
        missing_index = False
        for repo_entry in candidates:
            repo_row = (
                session.query(Repo)
                .filter(
                    Repo.tenant_id == tenant_id,
                    Repo.provider == repo_entry.provider,
                    Repo.name == repo_entry.project,
                )
                .first()
            )
            if repo_row is None:
                continue
            ready = _ready_commit_for(
                session, tenant_id, repo_row.id, deploy.commit
            )
            if ready is None:
                if (repo_row.id, deploy.commit) not in pending:
                    pending.append((repo_row.id, deploy.commit))
                missing_index = True
                continue
            matched = _match_in_repo(
                session, tenant_id, repo_row, ready.commit, frame
            )
            if matched is not None:
                hit_outcome = matched
                break
        if hit_outcome is not None:
            outcomes.append(hit_outcome)
        else:
            outcomes.append(_FrameOutcome(missing_index=missing_index))
    return outcomes, pending


def _keyword_tokens(text: str) -> list[str]:
    tokens: list[str] = []
    seen: set[str] = set()
    for token in re.findall(r"[A-Za-z0-9_]+", text.lower()):
        if len(token) < 3 or token in seen:
            continue
        seen.add(token)
        tokens.append(token)
        if len(tokens) >= 5:
            break
    return tokens


async def _fallback_keyword_search(
    ctx: ToolContext, code: Any, stacktrace_text: str
) -> ToolResult:
    tokens = _keyword_tokens(stacktrace_text)
    if not tokens:
        return ToolResult(
            ok=True,
            degraded=True,
            reason="stacktrace_unparsed",
            content="堆栈无法解析且无可用关键词，代码定位已降级。\n"
            + _untrusted(["[fallback] no keywords"]),
        )
    query = " ".join(tokens)

    def work() -> tuple[Any, dict[str, str]]:
        with code.session_scope() as session:
            result = build_code_search(session).search(
                ctx.tenant_id, query, limit=5
            )
            ids = {hit.repo_id for hit in result.hits}
            names: dict[str, str] = {}
            if ids:
                rows = (
                    session.query(Repo)
                    .filter(
                        Repo.tenant_id == ctx.tenant_id,
                        Repo.id.in_(ids),
                    )
                    .all()
                )
                names = {row.id: row.name for row in rows}
            return result, names

    result, names = await asyncio.to_thread(work)
    evidence: list[Evidence] = []
    lines: list[str] = []
    for hit in result.hits:
        repo_name = names.get(hit.repo_id, hit.repo_id)
        ev = Evidence(
            id=ctx.new_evidence_id(),
            kind=EvidenceKind.CODE,
            source=repo_name,
            locator=f"{repo_name}@{hit.commit}:{hit.path}:{hit.start_line}",
            excerpt=redact(hit.content)[:1200],
            query=query,
            score=hit.score,
        )
        evidence.append(ev)
        lines.append(
            f"{ev.id} | {repo_name}@{hit.commit[:8]} "
            f"{hit.path}:{hit.start_line}-{hit.end_line} | "
            f"{_display_text(hit.content)}"
        )
    header = f"堆栈无法解析，已降级为关键词检索（query={query}）。"
    if result.degraded:
        header += f" 检索降级原因: {result.reason}。"
    if not lines:
        lines.append("[fallback] 无匹配代码块")
    return ToolResult(
        ok=True,
        degraded=True,
        reason="stacktrace_unparsed",
        content=header + "\n" + _untrusted(lines),
        evidence=evidence,
    )


async def _resolve_stacktrace(
    args: ResolveStacktraceArgs, ctx: ToolContext
) -> ToolResult:
    if ctx.code is None:
        return _no_code(ctx)
    code = ctx.code
    frames = parse_stacktrace(
        args.stacktrace, max_frames=ctx.settings.stacktrace_max_frames
    )
    if frames:
        STACKTRACE_PARSES.labels(frames[0].language, "parsed").inc()
    else:
        STACKTRACE_PARSES.labels("unknown", "unparsed").inc()
    if not frames:
        return await _fallback_keyword_search(ctx, code, args.stacktrace)

    def work() -> tuple[
        str,
        DeployRef | None,
        list[_FrameOutcome],
        list[tuple[str, str]],
    ]:
        with code.session_scope() as session:
            deploy = resolve_deploy(
                session,
                tenant_id=ctx.tenant_id,
                service=args.service,
                env=args.env,
            )
            if deploy is None:
                return ("deploy_error", None, [], [])
            entry = get_service_entry(
                session, tenant_id=ctx.tenant_id, service=args.service
            )
            if entry is None or not entry.repos:
                return ("no_repos", deploy, [], [])
            outcomes, pending = _lookup_frames(
                session, ctx.tenant_id, frames, deploy, entry
            )
            return ("ok", deploy, outcomes, pending)

    status, deploy, outcomes, pending = await asyncio.to_thread(work)
    if status == "deploy_error" or deploy is None:
        return _degraded(
            "no_deploy_commit",
            f"服务 {args.service} 环境 {args.env} 无部署 commit，代码定位已降级。",
        )
    if status == "no_repos":
        return _degraded(
            "no_service_repos",
            f"服务 {args.service} 无仓库映射，代码定位已降级。",
        )
    for repo_id, commit in pending:
        await _enqueue_safely(ctx, ctx.tenant_id, repo_id, commit)

    evidence: list[Evidence] = []
    notes: list[str] = []
    for frame, outcome in zip(frames, outcomes, strict=True):
        if outcome.hit:
            tag = "[version_mismatch]" if outcome.version_mismatch else "[hit]"
            locator = (
                f"{outcome.repo_name}@{outcome.commit}:"
                f"{outcome.path}:{outcome.line}"
            )
            ev = Evidence(
                id=ctx.new_evidence_id(),
                kind=EvidenceKind.CODE,
                source=outcome.repo_name or "",
                locator=locator,
                excerpt=outcome.excerpt or "",
                query=(
                    f"resolve_stacktrace service={args.service} "
                    f"env={args.env} commit={deploy.commit}"
                ),
            )
            evidence.append(ev)
            symbol_text = f" {outcome.symbol}" if outcome.symbol else ""
            notes.append(f"{tag} {ev.id} | {locator}{symbol_text}")
        else:
            miss_tag = (
                "index_not_ready"
                if outcome.missing_index
                else "no_matching_symbol"
            )
            notes.append(
                f"[miss:{miss_tag}] {frame.path_hint or '-'}:"
                f"{frame.line or '-'} {frame.symbol_hint or ''}".rstrip()
            )
    hit_outcomes = [item for item in outcomes if item.hit]
    if not hit_outcomes:
        reason = (
            "index_not_ready"
            if any(item.missing_index for item in outcomes)
            else "no_matching_symbol"
        )
        degraded = True
    elif any(item.version_mismatch for item in hit_outcomes):
        reason = "version_mismatch"
        degraded = True
    else:
        reason = None
        degraded = False
    header = (
        f"解析 {len(frames)} 帧，命中 {len(hit_outcomes)} 个符号，"
        f"部署 commit={deploy.commit}"
    )
    if degraded:
        header += f"；降级原因: {reason}"
    return ToolResult(
        ok=True,
        degraded=degraded,
        reason=reason,
        content=header + "\n" + _untrusted(notes),
        evidence=evidence,
    )


# ---- code_search ----


async def _code_search(
    args: CodeSearchArgs, ctx: ToolContext
) -> ToolResult:
    if ctx.code is None:
        return _no_code(ctx)
    code = ctx.code
    if args.commit and not args.repo:
        return _degraded("invalid_arguments", "commit 需要配合 repo 参数。")
    limit = min(args.limit, ctx.settings.code_search_max_limit)

    def work() -> tuple[str, Any, dict[str, str]]:
        with code.session_scope() as session:
            repo_id: str | None = None
            if args.repo:
                repo = _tenant_repo(session, ctx.tenant_id, args.repo)
                if repo is None:
                    return ("repo_not_found", None, {})
                repo_id = repo.id
            result = build_code_search(session).search(
                ctx.tenant_id,
                args.query,
                repo_id=repo_id,
                commit=args.commit.lower() if args.commit else None,
                language=args.language,
                limit=limit,
            )
            ids = {hit.repo_id for hit in result.hits}
            names: dict[str, str] = {}
            if ids:
                rows = (
                    session.query(Repo)
                    .filter(
                        Repo.tenant_id == ctx.tenant_id,
                        Repo.id.in_(ids),
                    )
                    .all()
                )
                names = {row.id: row.name for row in rows}
            return ("ok", result, names)

    status, result, repo_names = await asyncio.to_thread(work)
    if status == "repo_not_found":
        return _degraded("repo_not_found", f"未找到仓库 {args.repo}。")
    if result.degraded and not result.hits:
        return _degraded(
            result.reason or "search_degraded",
            f"代码检索降级: {result.reason}。不会回退到 HEAD 或未部署提交。",
        )
    if not result.hits:
        return ToolResult(ok=True, content="未找到匹配代码块。")

    evidence: list[Evidence] = []
    lines: list[str] = []
    for hit in result.hits:
        repo_name = repo_names.get(hit.repo_id, hit.repo_id)
        ev = Evidence(
            id=ctx.new_evidence_id(),
            kind=EvidenceKind.CODE,
            source=repo_name,
            locator=f"{repo_name}@{hit.commit}:{hit.path}:{hit.start_line}",
            excerpt=redact(hit.content)[:2000],
            query=args.query,
            score=hit.score,
        )
        evidence.append(ev)
        lines.append(
            f"{ev.id} | {repo_name}@{hit.commit[:8]} "
            f"{hit.path}:{hit.start_line}-{hit.end_line} | "
            f"{_display_text(hit.content)}"
        )
    header = f"命中 {len(result.hits)} 个代码块。"
    if result.degraded:
        header += f" 检索降级原因: {result.reason}。"
    return ToolResult(
        ok=True,
        degraded=result.degraded,
        reason=result.reason,
        content=header + "\n" + _untrusted(lines),
        evidence=evidence,
    )


# ---- symbol_lookup ----


@dataclass
class _DefinitionInfo:
    symbol: str
    kind: str
    path: str
    start_line: int
    end_line: int
    signature: str
    doc: str | None
    excerpt: str


@dataclass
class _SymbolLookupData:
    error: str | None = None
    repo_name: str | None = None
    repo_id: str | None = None
    commit: str | None = None
    enqueue_commit: str | None = None
    definition: _DefinitionInfo | None = None
    refs: list[GrepMatch] = field(default_factory=list)
    grep_failed: bool = False


def _chunk_for_symbol(
    session: Session,
    tenant_id: str,
    repo_id: str,
    commit: str,
    path: str,
    start_line: int,
    end_line: int,
) -> CodeChunk | None:
    rows = (
        session.query(CodeChunk)
        .filter(
            CodeChunk.tenant_id == tenant_id,
            CodeChunk.repo_id == repo_id,
            CodeChunk.commit == commit,
            CodeChunk.path == path,
        )
        .order_by(CodeChunk.start_line)
        .all()
    )
    for row in rows:
        if (
            row.start_line <= start_line <= row.end_line
            or row.start_line <= end_line <= row.end_line
            or (row.start_line >= start_line and row.end_line <= end_line)
        ):
            return row
    return rows[0] if rows else None


async def _symbol_lookup(
    args: SymbolLookupArgs, ctx: ToolContext
) -> ToolResult:
    if ctx.code is None:
        return _no_code(ctx)
    code = ctx.code

    def work() -> _SymbolLookupData:
        with code.session_scope() as session:
            repo = _tenant_repo(session, ctx.tenant_id, args.repo)
            if repo is None:
                return _SymbolLookupData(error="repo_not_found")
            ready: RepoCommit | None = None
            if args.commit:
                ready = _find_ready_matching(
                    session, ctx.tenant_id, repo.id, args.commit
                )
                if ready is None:
                    target = args.commit.lower()
                    enqueue_commit = (
                        target if _COMMIT_HEX_RE.match(target) else None
                    )
                    return _SymbolLookupData(
                        error="index_not_ready",
                        repo_name=repo.name,
                        repo_id=repo.id,
                        enqueue_commit=enqueue_commit,
                    )
            else:
                deploy_commits = _deploy_commits_for_repo(
                    session, ctx.tenant_id, repo
                )
                if not deploy_commits:
                    return _SymbolLookupData(
                        error="no_deploy_commit",
                        repo_name=repo.name,
                        repo_id=repo.id,
                    )
                candidates: list[
                    tuple[tuple[int, str], tuple[int, float, str], RepoCommit]
                ] = []
                for env, commit in deploy_commits:
                    row = _ready_commit_for(
                        session, ctx.tenant_id, repo.id, commit
                    )
                    if row is not None:
                        candidates.append(
                            (_env_priority(env), _indexed_key(row), row)
                        )
                if not candidates:
                    return _SymbolLookupData(
                        error="index_not_ready",
                        repo_name=repo.name,
                        repo_id=repo.id,
                        enqueue_commit=deploy_commits[0][1],
                    )
                candidates.sort(key=lambda item: (item[0], -item[1][1]))
                ready = candidates[0][2]

            sym = (
                session.query(CodeSymbol)
                .filter(
                    CodeSymbol.tenant_id == ctx.tenant_id,
                    CodeSymbol.repo_id == repo.id,
                    CodeSymbol.commit == ready.commit,
                    CodeSymbol.symbol == args.fqname,
                )
                .first()
            )
            if sym is None:
                return _SymbolLookupData(
                    repo_name=repo.name,
                    repo_id=repo.id,
                    commit=ready.commit,
                )
            chunk = _chunk_for_symbol(
                session,
                ctx.tenant_id,
                repo.id,
                ready.commit,
                sym.path,
                sym.start_line,
                sym.end_line,
            )
            parts = [sym.signature]
            if sym.doc:
                parts.append(sym.doc)
            if chunk is not None:
                parts.append(chunk.content)
            definition = _DefinitionInfo(
                symbol=sym.symbol,
                kind=sym.kind,
                path=sym.path,
                start_line=sym.start_line,
                end_line=sym.end_line,
                signature=sym.signature,
                doc=sym.doc,
                excerpt=redact("\n".join(parts))[:2000],
            )
            refs: list[GrepMatch] = []
            grep_failed = False
            try:
                connector = code.connector_for(repo)
                repo_ref = code.repo_ref(repo)
                matches = connector.grep(
                    repo_ref,
                    ready.commit,
                    args.fqname.rsplit(".", 1)[-1],
                    path_prefix=repo.path_prefix.strip("/") or None,
                    limit=30,
                )
            except Exception as exc:
                grep_failed = True
                logger.warning(
                    "code.symbol_lookup_grep_failed",
                    repo_id=repo.id,
                    error_type=type(exc).__name__,
                )
                matches = []
            for match in matches:
                if (
                    match.path == sym.path
                    and sym.start_line <= match.line <= sym.end_line
                ):
                    continue
                refs.append(match)
                if len(refs) >= 15:
                    break
            return _SymbolLookupData(
                repo_name=repo.name,
                repo_id=repo.id,
                commit=ready.commit,
                definition=definition,
                refs=refs,
                grep_failed=grep_failed,
            )

    data = await asyncio.to_thread(work)
    if data.error == "repo_not_found":
        return _degraded("repo_not_found", f"未找到仓库 {args.repo}。")
    if data.error == "no_deploy_commit":
        return _degraded(
            "no_deploy_commit",
            f"仓库 {data.repo_name} 无服务目录部署记录，符号定位已降级。",
        )
    if data.error == "index_not_ready":
        if data.enqueue_commit and data.repo_id:
            await _enqueue_safely(
                ctx, ctx.tenant_id, data.repo_id, data.enqueue_commit
            )
        return _degraded(
            "index_not_ready",
            f"仓库 {data.repo_name} 的提交尚未索引，已请求索引，符号定位已降级。",
        )
    if data.definition is None:
        return ToolResult(
            ok=True,
            content=(
                f"未找到精确符号定义 {args.fqname}"
                f"（repo={data.repo_name}, commit={(data.commit or '')[:8]}）。"
                "可尝试 code_search。"
            ),
        )

    defn = data.definition
    repo_name = data.repo_name or ""
    commit = data.commit or ""
    query = f"symbol_lookup:{args.fqname}"
    definition_ev = Evidence(
        id=ctx.new_evidence_id(),
        kind=EvidenceKind.CODE,
        source=repo_name,
        locator=f"{repo_name}@{commit}:{defn.path}:{defn.start_line}",
        excerpt=defn.excerpt,
        query=query,
    )
    evidence = [definition_ev]
    lines = [
        f"[def] {definition_ev.id} | {defn.kind} {defn.symbol} "
        f"{defn.path}:{defn.start_line}-{defn.end_line} | "
        f"{_display_text(defn.signature, 200)}"
    ]
    for match in data.refs:
        ev = Evidence(
            id=ctx.new_evidence_id(),
            kind=EvidenceKind.CODE,
            source=repo_name,
            locator=f"{repo_name}@{commit}:{match.path}:{match.line}",
            excerpt=redact(match.text.strip())[:500],
            query=query,
        )
        evidence.append(ev)
        lines.append(
            f"[ref] {ev.id} | {match.path}:{match.line} | "
            f"{_display_text(match.text, 300)}"
        )
    header = (
        f"符号定义 {args.fqname} @ {repo_name}@{commit[:8]}；"
        f"调用方启发式命中 {len(data.refs)} 处"
    )
    if data.grep_failed:
        header += "（引用检索失败已跳过）"
    return ToolResult(
        ok=True,
        content=header + "\n" + _untrusted(lines),
        evidence=evidence,
    )


# ---- read_code ----


async def _read_code(args: ReadCodeArgs, ctx: ToolContext) -> ToolResult:
    if ctx.code is None:
        return _no_code(ctx)
    code = ctx.code
    start = args.start
    end = args.end if args.end is not None else start + 199
    if end < start:
        return ToolResult(ok=False, content="参数非法: end 必须 >= start")
    clipped = False
    if end - start + 1 > 200:
        end = start + 199
        clipped = True

    def work() -> tuple[str, str, str, str]:
        with code.session_scope() as session:
            repo = _tenant_repo(session, ctx.tenant_id, args.repo)
            if repo is None:
                return ("repo_not_found", "", "", "")
            try:
                repo_ref = code.repo_ref(repo)
                connector = code.connector_for(repo)
                full_sha = connector.resolve_commit(
                    repo_ref, args.commit.lower()
                )
                text = connector.read_file(
                    repo_ref,
                    full_sha,
                    args.path,
                    start=start,
                    end=end,
                )
            except (RepoError, ValueError) as exc:
                return (
                    "read_failed",
                    repo.name,
                    "",
                    redact(str(exc))[:300],
                )
            return ("ok", repo.name, full_sha, text)

    status, repo_name, full_sha, payload = await asyncio.to_thread(work)
    if status == "repo_not_found":
        return _degraded("repo_not_found", f"未找到仓库 {args.repo}。")
    if status == "read_failed":
        return ToolResult(
            ok=False,
            content=f"无法读取 {repo_name}@{args.commit}: {payload}",
        )
    excerpt = redact(payload)[:2000]
    ev = Evidence(
        id=ctx.new_evidence_id(),
        kind=EvidenceKind.CODE,
        source=repo_name,
        locator=f"{repo_name}@{full_sha}:{args.path}:{start}",
        excerpt=excerpt,
        query=f"read_code:{args.path}:{start}-{end}",
    )
    header = (
        f"已读取 {repo_name}@{full_sha[:8]}:{args.path}:{start}-{end}"
    )
    if clipped:
        header += "（已限制为 200 行）"
    return ToolResult(
        ok=True,
        content=header + "\n" + _untrusted([payload]),
        evidence=[ev],
    )


def build_core_code_tools() -> list[Tool]:
    return [
        Tool(
            name="resolve_stacktrace",
            description=(
                "解析堆栈帧并在部署 commit 上定位源码符号与行号（只读）。"
                "未索引/无部署 commit/行号对不上会返回 degraded 标记与原因。"
            ),
            handler=_resolve_stacktrace,
            args_model=ResolveStacktraceArgs,
        ),
        Tool(
            name="code_search",
            description=(
                "基于部署 commit 全文检索代码块（只读）。默认只检索服务目录"
                "部署引用的 commit，不会回退到 HEAD；降级时返回原因。"
            ),
            handler=_code_search,
            args_model=CodeSearchArgs,
        ),
        Tool(
            name="symbol_lookup",
            description=(
                "按精确符号名查询定义位置与签名，并用 grep 启发式查找调用方（只读）。"
            ),
            handler=_symbol_lookup,
            args_model=SymbolLookupArgs,
        ),
        Tool(
            name="read_code",
            description=(
                "读取仓库指定 commit 的文件行范围（只读，最多 200 行，拒绝路径穿越）。"
            ),
            handler=_read_code,
            args_model=ReadCodeArgs,
        ),
    ]


__all__ = [
    "CodeSearchArgs",
    "ReadCodeArgs",
    "ResolveStacktraceArgs",
    "SymbolLookupArgs",
    "UNTRUSTED_CLOSE",
    "UNTRUSTED_OPEN",
    "build_core_code_tools",
]
