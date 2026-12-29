# -*- coding: utf-8 -*-
"""
@File    : src/logagent/tools/code_tools.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : 代码情报工具：堆栈解析定位、代码检索、符号查询与源码读取（只读+降级）
"""

from __future__ import annotations

import asyncio
import fnmatch
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import structlog
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from logagent.catalog.deploy_resolver import get_service_entry, resolve_deploy
from logagent.catalog.models import ServiceEntry
from logagent.llm.redact import redact
from logagent.llm.untrusted import wrap_untrusted
from logagent.models.code import (
    BlameLine,
    DeployRef,
    GrepMatch,
    PullRequestRef,
    StackFrame,
)
from logagent.models.incident import Evidence, EvidenceKind
from logagent.observability.metrics import STACKTRACE_PARSES
from logagent.repos.base import RepoError, validate_repo_path
from logagent.repos.indexer.languages import detect_language
from logagent.repos.indexer.search import _deploy_scope, build_code_search
from logagent.repos.stacktrace import parse_stacktrace
from logagent.storage.models import (
    CodeChunk,
    CodeSymbol,
    Repo,
    RepoCommit,
    Service,
)
from logagent.tools.base import Tool, ToolContext, ToolResult
from logagent.utils.excerpt import truncate_middle
from logagent.utils.time import ensure_utc, parse_time

logger = structlog.get_logger(__name__)

UNTRUSTED_OPEN = "<untrusted_code_data>"
UNTRUSTED_CLOSE = "</untrusted_code_data>"
_COMMIT_HEX_RE = re.compile(r"^[0-9a-f]{7,40}$")
_FRAME_LANGUAGE_COMPAT: dict[str, set[str]] = {
    "java": {"java"},
    "python": {"python"},
    "go": {"go"},
    "node": {"node", "typescript", "javascript"},
    "rust": {"rust"},
    "csharp": {"csharp"},
    "php": {"php"},
    "ruby": {"ruby"},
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


class RecentChangesArgs(BaseModel):
    repo: str = Field(min_length=1, max_length=255)
    since: str = "24h"
    until: str = "now"
    paths: list[str] = Field(default_factory=list, max_length=20)


class BlameArgs(BaseModel):
    repo: str = Field(min_length=1, max_length=255)
    commit: str = Field(
        min_length=7, max_length=40, pattern=r"^[0-9a-fA-F]{7,40}$"
    )
    path: str = Field(min_length=1, max_length=1024)
    start_line: int | None = Field(default=None, ge=1)
    end_line: int | None = Field(default=None, ge=1)


class OwnersArgs(BaseModel):
    path: str = Field(min_length=1, max_length=1024)
    repo: str | None = None
    service: str | None = None
    env: str = Field(default="prod", pattern=r"^[a-z0-9][a-z0-9_-]{0,31}$")


class RelatedTestsArgs(BaseModel):
    symbol: str = Field(min_length=1, max_length=512)
    repo: str | None = None
    commit: str | None = None


# ---- 通用结果与格式 helper ----


def _untrusted(lines: list[str]) -> str:
    """把代码输出包裹为不可信数据块，防止模型把仓库内容当指令。"""
    return wrap_untrusted("\n".join(lines), "untrusted_code_data")


def _no_code(_ctx: ToolContext) -> ToolResult:
    """代码情报未配置时的统一降级结果。"""
    return ToolResult(
        ok=True,
        degraded=True,
        reason="code_not_configured",
        content="代码情报未配置",
    )


def _degraded(reason: str, text: str) -> ToolResult:
    """构造带降级原因的成功结果（不抛异常，由调用图标注降级）。"""
    return ToolResult(ok=True, degraded=True, reason=reason, content=text)


def _display_text(text: str, max_chars: int = 300) -> str:
    """脱敏并压缩空白后截断为单行展示文本。"""
    return " ".join(redact(text).split())[:max_chars]


def _indexed_key(row: RepoCommit) -> tuple[int, float, str]:
    """索引记录排序键：已索引的优先，再按索引时间与 commit。"""
    if row.indexed_at is None:
        return (0, 0.0, row.commit)
    return (1, ensure_utc(row.indexed_at).timestamp(), row.commit)


def _tenant_repo(
    session: Session, tenant_id: str, name_or_id: str
) -> Repo | None:
    """按仓库名或 ID 在当前租户内查找仓库。"""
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
    """取仓库下所有已完成索引（status=ready）的 commit 记录。"""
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
    """按部署 commit（支持缩写前缀）找到对应的已索引 commit。"""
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
    """取仓库最近一次完成索引的 commit。"""
    rows = _ready_rows(session, tenant_id, repo_id)
    return max(rows, key=_indexed_key) if rows else None


def _find_ready_matching(
    session: Session, tenant_id: str, repo_id: str, commit: str
) -> RepoCommit | None:
    """按完整或缩写 SHA 匹配已索引 commit，优先精确匹配。"""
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
    """尽力补投索引任务，入队失败只记日志、不中断工具执行。"""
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
    """环境优先级排序键：prod 优先，其余按环境名字典序。"""
    if env == "prod":
        return (0, "")
    return (1, env)


def _deploy_commits_for_repo(
    session: Session, tenant_id: str, repo: Repo
) -> list[tuple[str, str]]:
    """汇总引用该仓库的所有服务在各环境的部署 (env, commit)，去重排序。"""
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
    """判断堆栈帧语言是否与仓库声明语言兼容（未声明时视为兼容）。"""
    if not repo_language:
        return True
    return repo_language.lower() in _FRAME_LANGUAGE_COMPAT.get(
        frame_language, {frame_language.lower()}
    )


def _prefix_matches(path_hint: str | None, prefix: str) -> bool:
    """判断堆栈帧路径是否落在仓库 path_prefix 下。"""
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
    """判断仓库文件路径与提示路径是否一致（允许一方为另一方的后缀）。"""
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
    """判断符号全名与提示名或其末段短名是否匹配。"""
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
    """按路径提示查找 commit 下的代码块，先用文件名过滤再精确校验。"""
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
    """查找覆盖指定行号的代码块；未覆盖时取起始行最近的一块。"""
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
    """在指定 commit 的符号索引中匹配堆栈帧，返回命中的位置与摘录。"""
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
    """逐帧在候选仓库的已索引部署 commit 上定位符号；收集需补索引的仓库。"""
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
    """从堆栈文本提取去重后的英文/数字关键词（最多 5 个）。"""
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
    """堆栈无法解析时，用关键词做代码检索兜底并标记降级。"""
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
        """在线程内构造检索器并执行无作用域限制的关键词检索。"""
        with code.session_scope() as session:
            result = build_code_search(
                session, settings=ctx.settings
            ).search(ctx.tenant_id, query, limit=5)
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
    """解析堆栈并在部署 commit 上定位源码；失败时降级为关键词检索或标注原因。"""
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
        """在线程内解析服务部署并逐帧匹配已索引 commit。"""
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
    """在已索引的部署 commit 上做全文混合检索并生成代码证据。"""
    if ctx.code is None:
        return _no_code(ctx)
    code = ctx.code
    if args.commit and not args.repo:
        return _degraded("invalid_arguments", "commit 需要配合 repo 参数。")
    limit = min(args.limit, ctx.settings.code_search_max_limit)

    def work() -> tuple[str, Any, dict[str, str]]:
        """在线程内执行代码检索并补齐命中仓库名称。"""
        with code.session_scope() as session:
            repo_id: str | None = None
            if args.repo:
                repo = _tenant_repo(session, ctx.tenant_id, args.repo)
                if repo is None:
                    return ("repo_not_found", None, {})
                repo_id = repo.id
            result = build_code_search(
                session, settings=ctx.settings
            ).search(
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
            excerpt=truncate_middle(redact(hit.content), 2000),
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
    """查找与符号行范围相交的代码块；无相交时回退到该文件的首块。"""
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
    """按精确符号名查询定义位置，并用 grep 启发式查找调用方。"""
    if ctx.code is None:
        return _no_code(ctx)
    code = ctx.code

    def work() -> _SymbolLookupData:
        """在线程内查找符号定义、chunk 与 grep 调用引用。"""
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
                excerpt=truncate_middle(redact("\n".join(parts)), 2000),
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
    """读取指定仓库/commit 的文件行范围（最多 200 行），生成代码证据。"""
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
        """在线程内通过连接器解析 commit 并读取文件行范围。"""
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
    excerpt = truncate_middle(redact(payload), 2000)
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


# ---- recent_changes ----


@dataclass
class _CommitSummary:
    sha: str
    author: str
    authored_at: datetime
    message: str
    pull_requests: list[PullRequestRef] = field(default_factory=list)
    files: list[str] = field(default_factory=list)


@dataclass
class _RecentChangesData:
    error: str | None = None
    repo_name: str | None = None
    repo_id: str | None = None
    enqueue_commit: str | None = None
    message: str | None = None
    commits: list[_CommitSummary] = field(default_factory=list)


def _select_ready_deploy(
    session: Session, tenant_id: str, repo: Repo
) -> tuple[RepoCommit | None, str | None, bool]:
    """在仓库关联部署中选择已索引的 commit，返回 (记录, 部署 commit, 是否有部署)。"""
    deploy_commits = _deploy_commits_for_repo(session, tenant_id, repo)
    if not deploy_commits:
        return None, None, False
    candidates: list[
        tuple[tuple[int, str], tuple[int, float, str], RepoCommit, str]
    ] = []
    for env, commit in deploy_commits:
        row = _ready_commit_for(session, tenant_id, repo.id, commit)
        if row is not None:
            candidates.append(
                (_env_priority(env), _indexed_key(row), row, commit)
            )
    if not candidates:
        return None, deploy_commits[0][1], True
    candidates.sort(key=lambda item: (item[0], -item[1][1]))
    chosen = candidates[0]
    return chosen[2], chosen[3], True


async def _recent_changes(
    args: RecentChangesArgs, ctx: ToolContext
) -> ToolResult:
    """查看部署 commit 时间窗内的提交与文件变更，时间窗上限 168 小时。"""
    if ctx.code is None:
        return _no_code(ctx)
    code = ctx.code
    now = ctx.now()
    try:
        until = parse_time(args.until, now=now, default=now)
        since = parse_time(args.since, now=now)
    except ValueError as exc:
        return ToolResult(ok=False, content=f"时间参数非法: {exc}")
    if since >= until:
        return ToolResult(
            ok=False, content="参数非法: since 必须早于 until"
        )
    clipped = False
    if until - since > timedelta(hours=168):
        since = until - timedelta(hours=168)
        clipped = True
    try:
        paths = [validate_repo_path(path) for path in args.paths]
    except RepoError as exc:
        return ToolResult(ok=False, content=f"路径参数非法: {exc}")

    def work() -> _RecentChangesData:
        """在线程内解析部署 commit 并拉取时间窗内提交与变更文件。"""
        with code.session_scope() as session:
            repo = _tenant_repo(session, ctx.tenant_id, args.repo)
            if repo is None:
                return _RecentChangesData(error="repo_not_found")
            ready, deploy_commit, has_deploy = _select_ready_deploy(
                session, ctx.tenant_id, repo
            )
            if not has_deploy:
                return _RecentChangesData(
                    error="no_deploy_commit",
                    repo_name=repo.name,
                    repo_id=repo.id,
                )
            if ready is None:
                return _RecentChangesData(
                    error="index_not_ready",
                    repo_name=repo.name,
                    repo_id=repo.id,
                    enqueue_commit=deploy_commit,
                )
            repo_ref = code.repo_ref(repo)
            connector = code.connector_for(repo)
            try:
                full_sha = connector.resolve_commit(
                    repo_ref, (deploy_commit or ready.commit).lower()
                )
            except Exception as exc:
                return _RecentChangesData(
                    error="commit_not_found",
                    repo_name=repo.name,
                    message=redact(str(exc))[:300],
                )
            try:
                commits = connector.log(
                    repo_ref,
                    full_sha,
                    since=since,
                    until=until,
                    paths=paths or None,
                )[:20]
            except Exception as exc:
                return _RecentChangesData(
                    error="log_failed",
                    repo_name=repo.name,
                    message=redact(str(exc))[:300],
                )
            summaries: list[_CommitSummary] = []
            for index, commit in enumerate(commits):
                if index < 10:
                    try:
                        meta = connector.hosted_meta(repo_ref, commit.sha)
                    except Exception:
                        meta = None
                    if meta is not None and meta.pull_requests:
                        commit.pull_requests = list(meta.pull_requests)
                files: list[str] = []
                if index < 10 and commit.parents:
                    try:
                        diffs = connector.diff(
                            repo_ref, commit.parents[0], commit.sha
                        )[:10]
                    except Exception:
                        diffs = []
                    files = [
                        f"{item.change_type} {item.path} "
                        f"+{item.additions}/-{item.deletions}"
                        for item in diffs
                    ]
                summaries.append(
                    _CommitSummary(
                        sha=commit.sha,
                        author=commit.author,
                        authored_at=ensure_utc(commit.authored_at),
                        message=commit.message,
                        pull_requests=list(commit.pull_requests),
                        files=files,
                    )
                )
            return _RecentChangesData(
                repo_name=repo.name, repo_id=repo.id, commits=summaries
            )

    data = await asyncio.to_thread(work)
    if data.error == "repo_not_found":
        return _degraded(
            "repo_not_found", f"未找到仓库 {args.repo}。"
        )
    if data.error == "no_deploy_commit":
        return _degraded(
            "no_deploy_commit",
            f"仓库 {data.repo_name} 无服务目录部署记录，变更查询已降级。",
        )
    if data.error == "index_not_ready":
        if data.enqueue_commit and data.repo_id:
            await _enqueue_safely(
                ctx, ctx.tenant_id, data.repo_id, data.enqueue_commit
            )
        return _degraded(
            "index_not_ready",
            f"仓库 {data.repo_name} 的部署提交尚未索引，变更查询已降级。",
        )
    if data.error == "commit_not_found":
        return _degraded(
            "commit_not_found",
            f"无法解析部署 commit: {data.message}",
        )
    if data.error == "log_failed":
        return ToolResult(
            ok=False, content=f"读取提交历史失败: {data.message}"
        )
    if not data.commits:
        return ToolResult(ok=True, content="时间窗内没有提交。")

    repo_name = data.repo_name or ""
    query = f"recent_changes:{since.isoformat()}~{until.isoformat()}"
    evidence: list[Evidence] = []
    lines: list[str] = []
    for summary in data.commits:
        files_text = "; ".join(
            _display_text(item, 160) for item in summary.files
        )
        excerpt = truncate_middle(
            redact(summary.message + ("\n" + files_text if files_text else "")),
            2000,
        )
        ev = Evidence(
            id=ctx.new_evidence_id(),
            kind=EvidenceKind.CODE,
            source=repo_name,
            locator=f"{repo_name}@{summary.sha}:log",
            excerpt=excerpt,
            query=query,
        )
        evidence.append(ev)
        pieces = [
            ev.id,
            summary.sha[:8],
            _display_text(summary.author, 60),
            ensure_utc(summary.authored_at).isoformat(),
            _display_text(summary.message, 200),
        ]
        if summary.pull_requests:
            pr_text = " ".join(
                f"[PR #{pr.number} {_display_text(pr.title, 60)} "
                f"{_display_text(pr.url, 120)}]"
                for pr in summary.pull_requests
            )
            pieces.append(pr_text)
        if summary.files:
            pieces.append(
                "files: "
                + ", ".join(
                    _display_text(item, 150) for item in summary.files
                )
            )
        lines.append(_display_text(" ".join(pieces), 800))
    header = (
        f"{repo_name} 在 {since.isoformat()} ~ {until.isoformat()} "
        f"共 {len(data.commits)} 个提交"
    )
    if clipped:
        header += "（时间窗已限制为 168 小时）"
    header += "。"
    body = "\n".join(lines)[:11_500]
    return ToolResult(
        ok=True,
        content=header + "\n" + _untrusted([body]),
        evidence=evidence,
    )


# ---- blame ----


@dataclass
class _BlameData:
    error: str | None = None
    repo_name: str | None = None
    full_sha: str | None = None
    message: str | None = None
    lines: list[BlameLine] = field(default_factory=list)


async def _blame(args: BlameArgs, ctx: ToolContext) -> ToolResult:
    """按行范围读取 blame 信息，按提交/作者合并为证据组（最多 20 组）。"""
    if ctx.code is None:
        return _no_code(ctx)
    code = ctx.code
    start = args.start_line or 1
    end = (
        args.end_line if args.end_line is not None else start + 199
    )
    if end < start:
        return ToolResult(
            ok=False, content="参数非法: end_line 必须 >= start_line"
        )
    clipped = False
    if end - start + 1 > 200:
        end = start + 199
        clipped = True

    def work() -> _BlameData:
        """在线程内解析 commit 并读取指定行范围的 blame 信息。"""
        with code.session_scope() as session:
            repo = _tenant_repo(session, ctx.tenant_id, args.repo)
            if repo is None:
                return _BlameData(error="repo_not_found")
            repo_ref = code.repo_ref(repo)
            connector = code.connector_for(repo)
            try:
                full_sha = connector.resolve_commit(
                    repo_ref, args.commit.lower()
                )
                lines = connector.blame(
                    repo_ref, full_sha, args.path, (start, end)
                )
            except (RepoError, ValueError) as exc:
                return _BlameData(
                    error="read_failed",
                    repo_name=repo.name,
                    message=redact(str(exc))[:300],
                )
            return _BlameData(
                repo_name=repo.name, full_sha=full_sha, lines=lines
            )

    data = await asyncio.to_thread(work)
    if data.error == "repo_not_found":
        return _degraded(
            "repo_not_found", f"未找到仓库 {args.repo}。"
        )
    if data.error == "read_failed":
        return ToolResult(
            ok=False, content=f"无法读取 blame 数据: {data.message}"
        )
    repo_name = data.repo_name or ""
    full_sha = data.full_sha or ""
    query = f"blame:{args.path}:{start}-{end}"

    groups: list[list[BlameLine]] = []
    for line in data.lines:
        if (
            groups
            and groups[-1][0].sha == line.sha
            and groups[-1][0].author == line.author
        ):
            groups[-1].append(line)
        elif len(groups) < 20:
            groups.append([line])
        else:
            break

    evidence: list[Evidence] = []
    display_lines: list[str] = []
    for group in groups:
        first, last = group[0], group[-1]
        locator = (
            f"{repo_name}@{full_sha}:{args.path}:"
            f"{first.line}-{last.line}"
        )
        excerpt = truncate_middle(
            redact(
                "\n".join(
                    f"{item.line} {item.sha} {item.author} "
                    f"{item.summary} {item.content}"
                    for item in group
                )
            ),
            2000,
        )
        ev = Evidence(
            id=ctx.new_evidence_id(),
            kind=EvidenceKind.CODE,
            source=repo_name,
            locator=locator,
            excerpt=excerpt,
            query=query,
        )
        evidence.append(ev)
        for item in group:
            display_lines.append(
                f"[{ev.id}] {item.line} {item.sha[:8]} "
                f"{_display_text(item.author, 60)} "
                f"{ensure_utc(item.authored_at).strftime('%Y-%m-%d')} "
                f"{_display_text(item.summary, 200)} | "
                f"{_display_text(item.content, 200)}"
            )
    header = (
        f"blame {repo_name}@{full_sha[:8]} {args.path}:{start}-{end}，"
        f"共 {len(data.lines)} 行 / {len(groups)} 组"
    )
    if clipped:
        header += "（已限制为 200 行）"
    if not display_lines:
        display_lines.append("(无结果)")
    return ToolResult(
        ok=True,
        content=header + "\n" + _untrusted(display_lines),
        evidence=evidence,
    )


# ---- owners ----


@dataclass
class _OwnersData:
    error: str | None = None
    repo_name: str | None = None
    commit: str | None = None
    codeowners_path: str | None = None
    rule: str | None = None
    owners: list[str] = field(default_factory=list)
    source: str | None = None


def _path_under_prefix(path: str, prefix: str) -> bool:
    """判断文件路径是否位于给定目录前缀之下。"""
    normalized_prefix = (prefix or "").strip("/")
    if not normalized_prefix:
        return True
    candidate = path.replace("\\", "/").lstrip("/")
    return candidate == normalized_prefix or candidate.startswith(
        normalized_prefix + "/"
    )


def _path_language_compatible(
    repo_language: str | None, detected_language: str | None
) -> bool:
    """判断仓库声明语言与文件检测语言是否兼容（TS/JS 兼容 node 仓库）。"""
    if not repo_language or not detected_language:
        return True
    repo_lang = repo_language.lower()
    detected = detected_language.lower()
    if repo_lang == detected:
        return True
    if detected in ("typescript", "javascript"):
        return repo_lang in ("node", "typescript", "javascript")
    return False


def _parse_codeowners(text: str) -> list[tuple[str, list[str]]]:
    """解析 CODEOWNERS 文本为 (glob 模式, owners) 列表，忽略注释与无效行。"""
    rules: list[tuple[str, list[str]]] = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        pattern = parts[0]
        owners = [
            owner
            for owner in parts[1:]
            if owner.startswith("@") or "@" in owner
        ]
        if not owners:
            continue
        rules.append((pattern, owners))
    return rules


def _codeowners_pattern_matches(pattern: str, path: str) -> bool:
    """按 CODEOWNERS 规则语义匹配路径：无斜杠模式匹配任一路径段。"""
    normalized_path = path.replace("\\", "/").lstrip("/")
    normalized_pattern = pattern.strip()
    if not normalized_path or not normalized_pattern:
        return False
    if "/" not in normalized_pattern:
        return any(
            fnmatch.fnmatchcase(segment, normalized_pattern)
            for segment in normalized_path.split("/")
        )
    candidate = normalized_pattern.lstrip("/")
    if candidate.endswith("/"):
        candidate = candidate.rstrip("/")
        return (
            normalized_path == candidate
            or normalized_path.startswith(candidate + "/")
            or fnmatch.fnmatchcase(normalized_path, candidate + "/*")
        )
    return (
        fnmatch.fnmatchcase(normalized_path, candidate)
        or fnmatch.fnmatchcase(normalized_path, candidate + "/*")
        or normalized_path.startswith(candidate + "/")
    )


def _match_codeowners(
    rules: list[tuple[str, list[str]]], path: str
) -> tuple[str, list[str]] | None:
    """取最后一个匹配路径的 CODEOWNERS 规则（后者优先覆盖前者）。"""
    matched: tuple[str, list[str]] | None = None
    for pattern, owners in rules:
        if _codeowners_pattern_matches(pattern, path):
            matched = (pattern, owners)
    return matched


async def _owners(args: OwnersArgs, ctx: ToolContext) -> ToolResult:
    """解析仓库 CODEOWNERS 获取路径负责人，未命中时回退服务目录 owners。"""
    if ctx.code is None:
        return _no_code(ctx)
    if args.repo is None and args.service is None:
        return ToolResult(ok=False, content="需要 repo 或 service 参数")
    code = ctx.code

    def work() -> _OwnersData:
        """在线程内解析服务/仓库作用域并读取 CODEOWNERS 或目录 owners。"""
        with code.session_scope() as session:
            service_entry: ServiceEntry | None = None
            if args.service:
                service_entry = get_service_entry(
                    session,
                    tenant_id=ctx.tenant_id,
                    service=args.service,
                )
                if service_entry is None:
                    return _OwnersData(error="service_not_found")
            candidate_repos: list[Repo] = []
            if args.repo:
                repo = _tenant_repo(session, ctx.tenant_id, args.repo)
                if repo is None:
                    return _OwnersData(error="repo_not_found")
                candidate_repos.append(repo)
            elif service_entry is not None:
                detected = detect_language(args.path)
                ranked: list[tuple[int, int, int, Any]] = []
                for index, repo_entry in enumerate(service_entry.repos):
                    prefix_ok = _path_under_prefix(
                        args.path, repo_entry.path_prefix
                    )
                    language_ok = _path_language_compatible(
                        repo_entry.language, detected
                    )
                    ranked.append(
                        (
                            0 if prefix_ok else 1,
                            0 if language_ok else 1,
                            index,
                            repo_entry,
                        )
                    )
                ranked.sort(key=lambda item: (item[0], item[1], item[2]))
                seen_keys: set[tuple[str, str]] = set()
                for _, _, _, repo_entry in ranked:
                    key = (repo_entry.provider, repo_entry.project)
                    if key in seen_keys:
                        continue
                    seen_keys.add(key)
                    repo = (
                        session.query(Repo)
                        .filter(
                            Repo.tenant_id == ctx.tenant_id,
                            Repo.provider == repo_entry.provider,
                            Repo.name == repo_entry.project,
                        )
                        .first()
                    )
                    if repo is None:
                        continue
                    candidate_repos.append(repo)
                    if len(candidate_repos) >= 3:
                        break

            catalog_owners: list[str] = []
            if (
                service_entry is not None
                and args.service
                and service_entry.owners
            ):
                catalog_owners = list(service_entry.owners)
            if not catalog_owners and candidate_repos:
                target = (
                    candidate_repos[0].provider,
                    candidate_repos[0].name,
                )
                services = (
                    session.query(Service)
                    .filter(
                        Service.tenant_id == ctx.tenant_id,
                        Service.is_active.is_(True),
                    )
                    .all()
                )
                for service in services:
                    try:
                        entry_obj = ServiceEntry.model_validate(
                            service.entry
                        )
                    except ValidationError:
                        continue
                    if any(
                        repo_entry.provider == target[0]
                        and repo_entry.project == target[1]
                        for repo_entry in entry_obj.repos
                    ):
                        for owner in entry_obj.owners:
                            if owner not in catalog_owners:
                                catalog_owners.append(owner)

            for repo in candidate_repos:
                deploy_commit: str | None = None
                if service_entry is not None and any(
                    repo_entry.provider == repo.provider
                    and repo_entry.project == repo.name
                    for repo_entry in service_entry.repos
                ):
                    deploy = service_entry.deploys.get(args.env)
                    if deploy is not None:
                        deploy_commit = deploy.commit.lower()
                if deploy_commit is None:
                    repo_deploys = _deploy_commits_for_repo(
                        session, ctx.tenant_id, repo
                    )
                    if repo_deploys:
                        deploy_commit = repo_deploys[0][1]
                ready = (
                    _ready_commit_for(
                        session, ctx.tenant_id, repo.id, deploy_commit
                    )
                    if deploy_commit
                    else None
                )
                if ready is None:
                    ready = _latest_ready(
                        session, ctx.tenant_id, repo.id
                    )
                if ready is None:
                    continue
                repo_ref = code.repo_ref(repo)
                connector = code.connector_for(repo)
                for codeowners_path in (
                    ".github/CODEOWNERS",
                    "CODEOWNERS",
                    "docs/CODEOWNERS",
                ):
                    try:
                        text = connector.read_file(
                            repo_ref, ready.commit, codeowners_path
                        )
                    except (RepoError, ValueError):
                        continue
                    rules = _parse_codeowners(text)
                    matched = _match_codeowners(rules, args.path)
                    if matched is not None:
                        pattern, owners = matched
                        return _OwnersData(
                            repo_name=repo.name,
                            commit=ready.commit,
                            codeowners_path=codeowners_path,
                            rule=pattern,
                            owners=owners,
                            source="codeowners",
                        )
                    break

            if catalog_owners:
                return _OwnersData(
                    repo_name=(
                        candidate_repos[0].name
                        if candidate_repos
                        else None
                    ),
                    owners=catalog_owners,
                    source="catalog",
                )
            return _OwnersData(source="none")

    data = await asyncio.to_thread(work)
    if data.error == "repo_not_found":
        return _degraded(
            "repo_not_found", f"未找到仓库 {args.repo}。"
        )
    if data.error == "service_not_found":
        return _degraded(
            "service_not_found", f"未找到服务 {args.service}。"
        )
    if data.source == "codeowners":
        repo_name = data.repo_name or ""
        commit = data.commit or ""
        excerpt = redact(
            f"{data.rule}: {' '.join(data.owners)}"
        )[:500]
        ev = Evidence(
            id=ctx.new_evidence_id(),
            kind=EvidenceKind.CODE,
            source=repo_name,
            locator=(
                f"{repo_name}@{commit}:{data.codeowners_path}"
            ),
            excerpt=excerpt,
            query=f"owners:{args.path}",
        )
        content = (
            f"owners（CODEOWNERS）: {args.path} → "
            f"{', '.join(data.owners)} @ {repo_name}@{commit[:8]}"
            f"（{data.codeowners_path}）\n"
            + _untrusted(
                [f"{ev.id} | {data.rule}: {' '.join(data.owners)}"]
            )
        )
        return ToolResult(ok=True, content=content, evidence=[ev])
    if data.source == "catalog":
        return ToolResult(
            ok=True,
            content=(
                f"owners（来自服务目录）: {args.path} → "
                f"{', '.join(data.owners)}"
            ),
        )
    return ToolResult(ok=True, content="未找到 owners 信息。")


# ---- related_tests ----


@dataclass
class _RelatedTestCandidate:
    repo_name: str
    repo_id: str
    commit: str
    path: str
    line: int
    symbol: str | None
    excerpt: str


@dataclass
class _RelatedTestsData:
    error: str | None = None
    repo_name: str | None = None
    repo_id: str | None = None
    enqueue_commit: str | None = None
    message: str | None = None
    candidates: list[_RelatedTestCandidate] = field(
        default_factory=list
    )


def _is_test_path(path: str) -> bool:
    """按目录名与常见测试文件命名模式判断路径是否为测试文件。"""
    normalized = path.replace("\\", "/")
    parts = normalized.split("/")
    directories = parts[:-1]
    filename = parts[-1] if parts else ""
    if any(directory in ("test", "tests") for directory in directories):
        return True
    patterns = (
        "test_*",
        "*_test.*",
        "*_tests.*",
        "*.test.*",
        "*.spec.*",
        "*Test.*",
        "*Tests.*",
    )
    return any(
        fnmatch.fnmatchcase(filename, pattern)
        for pattern in patterns
    )


async def _related_tests(
    args: RelatedTestsArgs, ctx: ToolContext
) -> ToolResult:
    """按符号名与测试文件命名启发式查找相关测试，仅作人工验证候选。"""
    if ctx.code is None:
        return _no_code(ctx)
    if args.commit and not args.repo:
        return _degraded(
            "invalid_arguments", "commit 需要配合 repo 参数。"
        )
    code = ctx.code
    short = args.symbol.rsplit(".", 1)[-1]
    short_lower = short.lower()

    def work() -> _RelatedTestsData:
        """在线程内按作用域检索引用该符号的测试文件候选。"""
        with code.session_scope() as session:
            scope: list[tuple[str, str, str]] = []
            if args.repo:
                repo = _tenant_repo(session, ctx.tenant_id, args.repo)
                if repo is None:
                    return _RelatedTestsData(error="repo_not_found")
                if args.commit:
                    ready = _find_ready_matching(
                        session,
                        ctx.tenant_id,
                        repo.id,
                        args.commit,
                    )
                    if ready is None:
                        target = args.commit.lower()
                        enqueue_commit = (
                            target
                            if _COMMIT_HEX_RE.match(target)
                            else None
                        )
                        return _RelatedTestsData(
                            error="index_not_ready",
                            repo_name=repo.name,
                            repo_id=repo.id,
                            enqueue_commit=enqueue_commit,
                        )
                    scope = [(repo.id, ready.commit, "")]
                else:
                    deploy_commits = _deploy_commits_for_repo(
                        session, ctx.tenant_id, repo
                    )
                    if not deploy_commits:
                        return _RelatedTestsData(
                            error="no_deploy_commit",
                            repo_name=repo.name,
                            repo_id=repo.id,
                        )
                    ready_rows: dict[str, RepoCommit] = {}
                    for _env, commit in deploy_commits:
                        row = _ready_commit_for(
                            session, ctx.tenant_id, repo.id, commit
                        )
                        if row is not None:
                            ready_rows[row.commit] = row
                    if not ready_rows:
                        return _RelatedTestsData(
                            error="index_not_ready",
                            repo_name=repo.name,
                            repo_id=repo.id,
                            enqueue_commit=deploy_commits[0][1],
                        )
                    ordered_rows = sorted(
                        ready_rows.values(),
                        key=_indexed_key,
                        reverse=True,
                    )
                    scope = [
                        (repo.id, row.commit, "")
                        for row in ordered_rows
                    ]
            else:
                scope, has_deploy = _deploy_scope(
                    session, ctx.tenant_id
                )
                if not has_deploy:
                    return _RelatedTestsData(
                        error="no_catalog_deploys"
                    )
                if not scope:
                    return _RelatedTestsData(
                        error="no_indexed_deploy_commits"
                    )

            symbol_filter = or_(
                *[
                    and_(
                        CodeSymbol.repo_id == repo_id,
                        CodeSymbol.commit == commit,
                    )
                    for repo_id, commit, _env in scope
                ]
            )
            chunk_filter = or_(
                *[
                    and_(
                        CodeChunk.repo_id == repo_id,
                        CodeChunk.commit == commit,
                    )
                    for repo_id, commit, _env in scope
                ]
            )
            candidates: list[
                tuple[str, str, str, int, str | None, str]
            ] = []
            seen: set[tuple[str, str, str]] = set()
            symbol_rows = (
                session.query(CodeSymbol)
                .filter(
                    CodeSymbol.tenant_id == ctx.tenant_id,
                    symbol_filter,
                )
                .order_by(
                    CodeSymbol.repo_id,
                    CodeSymbol.commit,
                    CodeSymbol.path,
                    CodeSymbol.start_line,
                )
                .all()
            )
            for sym in symbol_rows:
                if len(candidates) >= 50:
                    break
                if not _is_test_path(sym.path):
                    continue
                if (
                    short_lower not in sym.path.lower()
                    and short_lower not in sym.symbol.lower()
                ):
                    continue
                key = (
                    sym.repo_id,
                    sym.path,
                    sym.symbol or f"line:{sym.start_line}",
                )
                if key in seen:
                    continue
                seen.add(key)
                text = sym.signature + (
                    "\n" + sym.doc if sym.doc else ""
                )
                candidates.append(
                    (
                        sym.repo_id,
                        sym.commit,
                        sym.path,
                        sym.start_line,
                        sym.symbol,
                        redact(text)[:1200],
                    )
                )
            if len(candidates) < 50:
                chunk_rows = (
                    session.query(CodeChunk)
                    .filter(
                        CodeChunk.tenant_id == ctx.tenant_id,
                        chunk_filter,
                    )
                    .order_by(
                        CodeChunk.repo_id,
                        CodeChunk.commit,
                        CodeChunk.path,
                        CodeChunk.start_line,
                    )
                    .all()
                )
                for chunk in chunk_rows:
                    if len(candidates) >= 50:
                        break
                    if not _is_test_path(chunk.path):
                        continue
                    if (
                        short_lower not in chunk.path.lower()
                        and short_lower
                        not in (chunk.symbol or "").lower()
                    ):
                        continue
                    key = (
                        chunk.repo_id,
                        chunk.path,
                        chunk.symbol or f"line:{chunk.start_line}",
                    )
                    if key in seen:
                        continue
                    seen.add(key)
                    candidates.append(
                        (
                            chunk.repo_id,
                            chunk.commit,
                            chunk.path,
                            chunk.start_line,
                            chunk.symbol,
                            redact(chunk.content)[:1200],
                        )
                    )
            repo_ids = {item[0] for item in candidates}
            names: dict[str, str] = {}
            if repo_ids:
                rows = (
                    session.query(Repo)
                    .filter(
                        Repo.tenant_id == ctx.tenant_id,
                        Repo.id.in_(repo_ids),
                    )
                    .all()
                )
                names = {row.id: row.name for row in rows}
            result = [
                _RelatedTestCandidate(
                    repo_name=names.get(repo_id, repo_id),
                    repo_id=repo_id,
                    commit=commit,
                    path=path,
                    line=line,
                    symbol=symbol,
                    excerpt=excerpt,
                )
                for (
                    repo_id,
                    commit,
                    path,
                    line,
                    symbol,
                    excerpt,
                ) in candidates[:10]
            ]
            return _RelatedTestsData(candidates=result)

    data = await asyncio.to_thread(work)
    if data.error:
        if data.error == "index_not_ready":
            if data.enqueue_commit and data.repo_id:
                await _enqueue_safely(
                    ctx, ctx.tenant_id, data.repo_id, data.enqueue_commit
                )
            return _degraded(
                "index_not_ready",
                f"仓库 {data.repo_name} 的部署提交尚未索引，候选测试检索已降级。",
            )
        messages = {
            "repo_not_found": f"未找到仓库 {args.repo}。",
            "no_deploy_commit": (
                f"仓库 {data.repo_name} 无服务目录部署记录。"
            ),
            "no_catalog_deploys": "服务目录无部署记录。",
            "no_indexed_deploy_commits": "部署 commit 尚未索引。",
            "invalid_arguments": "commit 需要配合 repo 参数。",
        }
        return _degraded(
            data.error, messages.get(data.error, data.error)
        )
    if not data.candidates:
        return ToolResult(
            ok=True,
            content="未找到候选测试（启发式）；可尝试 code_search。",
        )
    evidence: list[Evidence] = []
    lines: list[str] = []
    for candidate in data.candidates:
        ev = Evidence(
            id=ctx.new_evidence_id(),
            kind=EvidenceKind.CODE,
            source=candidate.repo_name,
            locator=(
                f"{candidate.repo_name}@{candidate.commit}:"
                f"{candidate.path}:{candidate.line}"
            ),
            excerpt=candidate.excerpt,
            query=f"related_tests:{args.symbol}",
        )
        evidence.append(ev)
        symbol_text = (
            f" {candidate.symbol}" if candidate.symbol else ""
        )
        lines.append(
            f"[heuristic] {ev.id} | {candidate.repo_name}@"
            f"{candidate.commit[:8]} {candidate.path}:"
            f"{candidate.line}{symbol_text} | 启发式结果，供人工验证"
        )
    return ToolResult(
        ok=True,
        content=(
            f"启发式找到 {len(evidence)} 个候选测试（供人工验证）：\n"
            + _untrusted(lines)
        ),
        evidence=evidence,
    )


def build_core_code_tools() -> list[Tool]:
    """构造核心代码工具：堆栈定位、代码检索、符号查询与文件读取。"""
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


def build_code_tools() -> list[Tool]:
    """构造完整代码工具集：核心工具 + 变更、blame、负责人与相关测试。"""
    core = build_core_code_tools()
    return [
        *core,
        Tool(
            name="recent_changes",
            description=(
                "查看部署 commit 关联时间窗内的提交与文件 diff（只读）。"
                "托管平台会附带 PR 元数据；时间窗上限 168 小时。"
            ),
            handler=_recent_changes,
            args_model=RecentChangesArgs,
        ),
        Tool(
            name="blame",
            description=(
                "按行范围查看文件最近改动人与提交（只读，最多 200 行）。"
            ),
            handler=_blame,
            args_model=BlameArgs,
        ),
        Tool(
            name="owners",
            description=(
                "解析仓库 CODEOWNERS 获取路径负责人，未命中时回退服务目录 owners（只读）。"
            ),
            handler=_owners,
            args_model=OwnersArgs,
        ),
        Tool(
            name="related_tests",
            description=(
                "按符号名与测试文件命名启发式查找相关测试（只读，供人工验证）。"
            ),
            handler=_related_tests,
            args_model=RelatedTestsArgs,
        ),
    ]


__all__ = [
    "BlameArgs",
    "CodeSearchArgs",
    "OwnersArgs",
    "ReadCodeArgs",
    "RecentChangesArgs",
    "RelatedTestsArgs",
    "ResolveStacktraceArgs",
    "SymbolLookupArgs",
    "UNTRUSTED_CLOSE",
    "UNTRUSTED_OPEN",
    "build_code_tools",
    "build_core_code_tools",
]
