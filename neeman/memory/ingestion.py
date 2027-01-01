"""Document / artifact ingestion into scoped memory.

Only local files are read. Remote URLs are deliberately not fetched to avoid
SSRF and implicit trust boundaries. Every chunk is written through
``MemoryManager`` with an explicit ``(scope, scope_id)`` and therefore inherits
redaction, encryption, TTL, audit and vector-index behavior.
"""

from __future__ import annotations

import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from neeman.memory.manager import MemoryManager
from neeman.memory.models import MemoryEntry, MemoryKind, MemoryScope


_MEDIA_TYPES_BY_EXTENSION = {
    ".txt": "text/plain",
    ".log": "text/plain",
    ".rst": "text/plain",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".json": "application/json",
    ".jsonl": "application/jsonl",
    ".ndjson": "application/jsonl",
    ".csv": "text/csv",
    ".tsv": "text/tab-separated-values",
    ".yaml": "application/yaml",
    ".yml": "application/yaml",
    ".toml": "application/toml",
    ".xml": "application/xml",
    ".html": "text/html",
    ".htm": "text/html",
    ".py": "text/x-python",
    ".js": "text/javascript",
    ".jsx": "text/javascript",
    ".ts": "text/typescript",
    ".tsx": "text/typescript",
    ".java": "text/x-java",
    ".go": "text/x-go",
    ".rs": "text/x-rust",
    ".c": "text/x-c",
    ".h": "text/x-c",
    ".cpp": "text/x-c++",
    ".cs": "text/x-csharp",
    ".rb": "text/x-ruby",
    ".php": "text/x-php",
    ".sh": "text/x-shellscript",
    ".ps1": "text/x-powershell",
    ".sql": "application/sql",
    ".vue": "text/plain",
    ".svelte": "text/plain",
}


@dataclass(frozen=True)
class IngestionResult:
    source_name: str
    media_type: str
    byte_size: int
    chunks: int
    memory_ids: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_name": self.source_name,
            "media_type": self.media_type,
            "byte_size": self.byte_size,
            "chunks": self.chunks,
            "memory_ids": list(self.memory_ids),
        }


class DocumentIngestor:
    """Split local documents/artifacts into bounded memory chunks."""

    def __init__(
        self,
        manager: MemoryManager,
        *,
        chunk_size: int = 1000,
        chunk_overlap: int = 100,
        max_document_bytes: int = 1_000_000,
        max_chunks: int = 500,
    ) -> None:
        if not isinstance(manager, MemoryManager):
            raise TypeError("manager must be a MemoryManager instance.")
        for name, value in (
            ("chunk_size", chunk_size),
            ("max_document_bytes", max_document_bytes),
            ("max_chunks", max_chunks),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer.")
        if chunk_size < 32:
            raise ValueError("chunk_size must be at least 32 characters.")
        if (
            isinstance(chunk_overlap, bool)
            or not isinstance(chunk_overlap, int)
            or chunk_overlap < 0
            or chunk_overlap >= chunk_size
        ):
            raise ValueError(
                "chunk_overlap must be a non-negative integer smaller than chunk_size."
            )
        self.manager = manager
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap
        self.max_document_bytes = max_document_bytes
        self.max_chunks = max_chunks

    def chunk_text(self, text: str) -> list[str]:
        if not isinstance(text, str):
            raise TypeError("text must be a string.")
        normalized = text.replace("\r\n", "\n").replace("\r", "\n")
        if not normalized.strip():
            raise ValueError("Document text cannot be empty.")
        if len(normalized) > self.max_document_bytes:
            raise ValueError(
                "Document text exceeds max_document_bytes "
                f"({self.max_document_bytes})."
            )
        chunks: list[str] = []
        start = 0
        length = len(normalized)
        while start < length:
            target_end = min(start + self.chunk_size, length)
            end = target_end
            if target_end < length:
                window = normalized[start:target_end]
                boundary = max(window.rfind("\n"), window.rfind(" "))
                if boundary >= self.chunk_size // 2:
                    end = start + boundary + 1
            chunk = normalized[start:end].strip()
            if chunk:
                chunks.append(chunk)
            if len(chunks) > self.max_chunks:
                raise ValueError(
                    f"Document exceeds max_chunks ({self.max_chunks})."
                )
            if end >= length:
                break
            next_start = max(end - self.chunk_overlap, start + 1)
            if self.chunk_overlap == 0:
                while next_start < length and normalized[next_start] in "\n\r\t ":
                    next_start += 1
            start = next_start
        return chunks

    def _validate_scope(self, scope: MemoryScope, scope_id: str) -> tuple[MemoryScope, str]:
        if not isinstance(scope, MemoryScope):
            try:
                scope = MemoryScope(scope)
            except (ValueError, TypeError) as exc:
                raise ValueError(f"Invalid memory scope: {scope}") from exc
        if not isinstance(scope_id, str) or not scope_id.strip():
            raise ValueError("scope_id cannot be empty.")
        return scope, scope_id

    def _prepare_chunks(
        self,
        text: str,
        *,
        source_name: str,
        media_type: str,
        scope: MemoryScope,
        scope_id: str,
        kind: MemoryKind,
        tags: list[str] | None,
        metadata: dict[str, Any] | None,
        importance: float,
        ttl_seconds: float | None,
    ) -> tuple[
        list[str],
        list[str],
        list[dict[str, Any]],
    ]:
        scope, scope_id = self._validate_scope(scope, scope_id)
        if not isinstance(source_name, str) or not source_name.strip():
            raise ValueError("source_name cannot be empty.")
        safe_source = Path(source_name.strip()).name
        if not safe_source or safe_source in {".", ".."}:
            raise ValueError("source_name is invalid.")
        if not isinstance(media_type, str) or not media_type.strip():
            raise ValueError("media_type cannot be empty.")
        if tags is not None:
            if not isinstance(tags, list) or any(
                not isinstance(tag, str) or not tag.strip() for tag in tags
            ):
                raise ValueError("tags must be a list of non-empty strings.")
        if metadata is not None and not isinstance(metadata, dict):
            raise TypeError("metadata must be a dictionary or None.")
        chunks = self.chunk_text(text)
        all_tags: list[str] = []
        for tag in [*(tags or []), "ingested"]:
            normalized_tag = tag.strip()
            if normalized_tag not in all_tags:
                all_tags.append(normalized_tag)
        base_metadata = dict(metadata or {})
        chunk_metadata: list[dict[str, Any]] = []
        for index, _chunk in enumerate(chunks):
            item = dict(base_metadata)
            item.update(
                {
                    "source_name": safe_source,
                    "media_type": media_type.strip(),
                    "chunk_index": index,
                    "chunk_count": len(chunks),
                }
            )
            chunk_metadata.append(item)
        return chunks, all_tags, chunk_metadata

    def ingest_text(
        self,
        text: str,
        *,
        source_name: str,
        scope: MemoryScope,
        scope_id: str,
        kind: MemoryKind = MemoryKind.KNOWLEDGE,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        importance: float = 0.5,
        ttl_seconds: float | None = None,
        task_id: str | None = None,
    ) -> IngestionResult:
        chunks, all_tags, chunk_metadata = self._prepare_chunks(
            text,
            source_name=source_name,
            media_type="text/plain",
            scope=scope,
            scope_id=scope_id,
            kind=kind,
            tags=tags,
            metadata=metadata,
            importance=importance,
            ttl_seconds=ttl_seconds,
        )
        scope, scope_id = self._validate_scope(scope, scope_id)
        saved: list[MemoryEntry] = []
        try:
            for chunk, item_metadata in zip(chunks, chunk_metadata):
                saved.append(
                    self.manager.remember(
                        chunk,
                        scope=scope,
                        scope_id=scope_id,
                        kind=kind,
                        tags=list(all_tags),
                        metadata=item_metadata,
                        importance=importance,
                        ttl_seconds=ttl_seconds,
                        source_task_id=task_id,
                        task_id=task_id,
                    )
                )
        except Exception:
            for entry in saved:
                try:
                    self.manager.forget(
                        entry.memory_id,
                        scope=scope,
                        scope_id=scope_id,
                        task_id=task_id,
                    )
                except Exception:
                    pass
            raise
        return IngestionResult(
            source_name=chunk_metadata[0]["source_name"],
            media_type="text/plain",
            byte_size=len(text.encode("utf-8")),
            chunks=len(saved),
            memory_ids=tuple(entry.memory_id for entry in saved),
        )

    async def aingest_text(
        self,
        text: str,
        *,
        source_name: str,
        scope: MemoryScope,
        scope_id: str,
        kind: MemoryKind = MemoryKind.KNOWLEDGE,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        importance: float = 0.5,
        ttl_seconds: float | None = None,
        task_id: str | None = None,
    ) -> IngestionResult:
        chunks, all_tags, chunk_metadata = self._prepare_chunks(
            text,
            source_name=source_name,
            media_type="text/plain",
            scope=scope,
            scope_id=scope_id,
            kind=kind,
            tags=tags,
            metadata=metadata,
            importance=importance,
            ttl_seconds=ttl_seconds,
        )
        scope, scope_id = self._validate_scope(scope, scope_id)
        saved: list[MemoryEntry] = []
        try:
            for chunk, item_metadata in zip(chunks, chunk_metadata):
                saved.append(
                    await self.manager.aremember(
                        chunk,
                        scope=scope,
                        scope_id=scope_id,
                        kind=kind,
                        tags=list(all_tags),
                        metadata=item_metadata,
                        importance=importance,
                        ttl_seconds=ttl_seconds,
                        source_task_id=task_id,
                        task_id=task_id,
                    )
                )
        except Exception:
            for entry in saved:
                try:
                    self.manager.forget(
                        entry.memory_id,
                        scope=scope,
                        scope_id=scope_id,
                        task_id=task_id,
                    )
                except Exception:
                    pass
            raise
        return IngestionResult(
            source_name=chunk_metadata[0]["source_name"],
            media_type="text/plain",
            byte_size=len(text.encode("utf-8")),
            chunks=len(saved),
            memory_ids=tuple(entry.memory_id for entry in saved),
        )

    def _read_artifact(self, path: str | Path) -> tuple[str, str, str, int]:
        artifact_path = Path(path)
        if artifact_path.is_symlink() or (
            hasattr(artifact_path, "is_junction")
            and artifact_path.is_junction()
        ):
            raise ValueError("Refusing to ingest a symbolic link or junction.")
        try:
            file_stat = artifact_path.stat()
        except OSError as exc:
            raise ValueError(f"Unable to access artifact: {exc}") from exc
        if not stat.S_ISREG(file_stat.st_mode):
            raise ValueError("Artifact must be a regular file.")
        extension = artifact_path.suffix.lower()
        media_type = _MEDIA_TYPES_BY_EXTENSION.get(extension)
        if media_type is None:
            raise ValueError(
                f"Unsupported artifact type: {extension or '<no extension>'}"
            )
        if file_stat.st_size < 1:
            raise ValueError("Artifact is empty.")
        if file_stat.st_size > self.max_document_bytes:
            raise ValueError(
                "Artifact exceeds max_document_bytes "
                f"({self.max_document_bytes})."
            )
        try:
            with artifact_path.open("rb") as handle:
                raw = handle.read(self.max_document_bytes + 1)
        except OSError as exc:
            raise ValueError(f"Unable to read artifact: {exc}") from exc
        if len(raw) > self.max_document_bytes:
            raise ValueError(
                "Artifact exceeds max_document_bytes "
                f"({self.max_document_bytes})."
            )
        if b"\x00" in raw:
            raise ValueError("Binary artifacts are not supported.")
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ValueError("Artifact must be valid UTF-8 text.") from exc
        if not text.strip():
            raise ValueError("Artifact contains no text content.")
        return text, artifact_path.name, media_type, len(raw)

    def ingest_file(
        self,
        path: str | Path,
        *,
        scope: MemoryScope,
        scope_id: str,
        kind: MemoryKind = MemoryKind.KNOWLEDGE,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        importance: float = 0.5,
        ttl_seconds: float | None = None,
        task_id: str | None = None,
    ) -> IngestionResult:
        text, source_name, media_type, byte_size = self._read_artifact(path)
        chunks, all_tags, chunk_metadata = self._prepare_chunks(
            text,
            source_name=source_name,
            media_type=media_type,
            scope=scope,
            scope_id=scope_id,
            kind=kind,
            tags=tags,
            metadata=metadata,
            importance=importance,
            ttl_seconds=ttl_seconds,
        )
        scope, scope_id = self._validate_scope(scope, scope_id)
        saved: list[MemoryEntry] = []
        try:
            for chunk, item_metadata in zip(chunks, chunk_metadata):
                saved.append(
                    self.manager.remember(
                        chunk,
                        scope=scope,
                        scope_id=scope_id,
                        kind=kind,
                        tags=list(all_tags),
                        metadata=item_metadata,
                        importance=importance,
                        ttl_seconds=ttl_seconds,
                        source_task_id=task_id,
                        task_id=task_id,
                    )
                )
        except Exception:
            for entry in saved:
                try:
                    self.manager.forget(
                        entry.memory_id,
                        scope=scope,
                        scope_id=scope_id,
                        task_id=task_id,
                    )
                except Exception:
                    pass
            raise
        return IngestionResult(
            source_name=source_name,
            media_type=media_type,
            byte_size=byte_size,
            chunks=len(saved),
            memory_ids=tuple(entry.memory_id for entry in saved),
        )

    async def aingest_file(
        self,
        path: str | Path,
        *,
        scope: MemoryScope,
        scope_id: str,
        kind: MemoryKind = MemoryKind.KNOWLEDGE,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        importance: float = 0.5,
        ttl_seconds: float | None = None,
        task_id: str | None = None,
    ) -> IngestionResult:
        text, source_name, media_type, byte_size = self._read_artifact(path)
        chunks, all_tags, chunk_metadata = self._prepare_chunks(
            text,
            source_name=source_name,
            media_type=media_type,
            scope=scope,
            scope_id=scope_id,
            kind=kind,
            tags=tags,
            metadata=metadata,
            importance=importance,
            ttl_seconds=ttl_seconds,
        )
        scope, scope_id = self._validate_scope(scope, scope_id)
        saved: list[MemoryEntry] = []
        try:
            for chunk, item_metadata in zip(chunks, chunk_metadata):
                saved.append(
                    await self.manager.aremember(
                        chunk,
                        scope=scope,
                        scope_id=scope_id,
                        kind=kind,
                        tags=list(all_tags),
                        metadata=item_metadata,
                        importance=importance,
                        ttl_seconds=ttl_seconds,
                        source_task_id=task_id,
                        task_id=task_id,
                    )
                )
        except Exception:
            for entry in saved:
                try:
                    self.manager.forget(
                        entry.memory_id,
                        scope=scope,
                        scope_id=scope_id,
                        task_id=task_id,
                    )
                except Exception:
                    pass
            raise
        return IngestionResult(
            source_name=source_name,
            media_type=media_type,
            byte_size=byte_size,
            chunks=len(saved),
            memory_ids=tuple(entry.memory_id for entry in saved),
        )
