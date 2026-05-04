"""Sliding-window line chunker for non-Python source files.

Used for JS, TS, Go, Java, Markdown, YAML, JSON, and similar files that
don't have a Python AST. Splits the file into overlapping fixed-size
line windows so that:

  a) Code context is not cut off at chunk boundaries (overlap ensures
     a function or block split across a boundary appears intact in at
     least one chunk).
  b) Chunk sizes remain predictable regardless of file structure
     (unlike AST chunking, which can produce very large class chunks).

Window / overlap / step relationship:
  step  = window - overlap
  chunk i covers lines [i*step + 1, i*step + window]

Example with window=50, overlap=10:
  chunk 0: lines  1–50
  chunk 1: lines 41–90   (10-line overlap with chunk 0)
  chunk 2: lines 81–130  (10-line overlap with chunk 1)
  ...

Chunk metadata fields:
  text        — joined text of the window lines (stripped)
  file        — absolute path to the source file
  type        — always "lines" (distinguishes from AST chunks)
  start_line  — 1-based first line of the window
  end_line    — 1-based last line of the window
"""
import logging
import os

logger = logging.getLogger("code-assistant.line_chunker")


class LineChunker:
    """Split any text file into overlapping line-window chunks."""

    def __init__(self, window: int = 50, overlap: int = 10):
        """
        Args:
            window:  Number of lines per chunk. 50 fits roughly 1–3 small
                     functions and keeps token counts reasonable for the LLM.
            overlap: Lines shared between consecutive chunks. 10 lines of
                     overlap ensures no import block, function signature, or
                     closing brace is stranded at a boundary.
        """
        if overlap >= window:
            raise ValueError(
                f"overlap ({overlap}) must be less than window ({window})"
            )
        self.window  = window
        self.overlap = overlap

    def chunk_file(self, file_path: str) -> list[dict]:
        """Read file_path and return a list of chunk dicts.

        Files that cannot be read (permission error, binary content, etc.)
        are silently skipped and return [].
        """
        try:
            # errors="ignore" handles any non-UTF-8 bytes (e.g., in minified
            # JS or files with mixed encodings) without crashing.
            with open(file_path, "r", encoding="utf-8", errors="ignore") as fh:
                lines = fh.readlines()
        except OSError:
            logger.warning("Cannot read file: %s", file_path)
            return []

        if not lines:
            return []

        # step is how far the window advances each iteration.
        # Smaller step = more overlap = more chunks but better boundary coverage.
        step = self.window - self.overlap
        chunks: list[dict] = []
        i = 0
        while i < len(lines):
            end  = min(i + self.window, len(lines))
            text = "".join(lines[i:end]).strip()

            # Skip windows that are entirely whitespace (e.g., trailing blank lines)
            if text:
                chunks.append(
                    {
                        "text":       text,
                        "file":       file_path,
                        "type":       "lines",
                        "start_line": i + 1,   # 1-based for display
                        "end_line":   end,
                    }
                )
            i += step

        return chunks

    def chunk_files(self, file_paths: list[str]) -> list[dict]:
        """Chunk multiple files and return all chunks concatenated."""
        all_chunks: list[dict] = []
        for path in file_paths:
            all_chunks.extend(self.chunk_file(path))
        logger.info(
            "LineChunker: %d chunks from %d files",
            len(all_chunks),
            len(file_paths),
        )
        return all_chunks
