"""AST-based Python source chunker.

Produces one chunk per top-level function and one chunk per top-level class
(which already contains all its methods in its source text).

Why ast.iter_child_nodes instead of ast.walk?
─────────────────────────────────────────────
ast.walk() visits every node in the entire syntax tree recursively. This
means a method defined inside a class (e.g., MyClass.do_work) appears twice:
  1. As a FunctionDef node while walking inside the ClassDef subtree.
  2. As part of the ClassDef node's source text.

Using ast.iter_child_nodes(tree) iterates only the *direct* children of the
module — i.e., top-level functions and classes. Methods inside a class are
not visited as standalone FunctionDef nodes. The class chunk already contains
their full source code, so no information is lost and the index stays lean.

Chunk metadata fields:
  text        — the full source text of the symbol
  symbol      — the function or class name (used in source citations)
  type        — "function" or "class"
  file        — absolute path to the source file
  start_line  — 1-based line number where the symbol starts
  end_line    — 1-based line number where the symbol ends
"""
import ast
import logging

logger = logging.getLogger("code-assistant.code_chunker")


class PythonCodeChunker:

    def read_file(self, file_path: str) -> str:
        """Read file_path as UTF-8 text. Returns empty string on any error."""
        try:
            with open(file_path, "r", encoding="utf-8") as fh:
                return fh.read()
        except Exception:
            return ""

    def extract_segment(self, source_lines: list[str], start: int, end: int) -> str:
        """Extract lines [start, end] (1-based, inclusive) from source_lines."""
        # AST line numbers are 1-based, list indices are 0-based
        return "\n".join(source_lines[start - 1 : end])

    def chunk_file(self, file_path: str) -> list[dict]:
        """Parse file_path with the Python AST and return one chunk per
        top-level function or class definition.

        Skips files that are empty or have syntax errors (logs a warning).
        Handles both regular (def) and async (async def) functions.
        """
        source = self.read_file(file_path)
        if not source.strip():
            return []

        try:
            tree = ast.parse(source)
        except SyntaxError:
            logger.warning("Skipping unparseable file: %s", file_path)
            return []

        source_lines = source.splitlines()
        chunks: list[dict] = []

        # iter_child_nodes yields only direct children of the Module node.
        # This is intentionally shallower than ast.walk() — see module docstring.
        for node in ast.iter_child_nodes(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                node_type = "function"
            elif isinstance(node, ast.ClassDef):
                # The class chunk includes all method bodies verbatim.
                # Methods are NOT emitted as separate chunks.
                node_type = "class"
            else:
                # Skip module-level imports, assignments, etc. — they add
                # noise to search results without useful semantic content.
                continue

            start = node.lineno
            end   = node.end_lineno or node.lineno  # end_lineno added in Python 3.8+
            text  = self.extract_segment(source_lines, start, end)

            chunks.append(
                {
                    "text":       text,
                    "symbol":     node.name,
                    "type":       node_type,
                    "file":       file_path,
                    "start_line": start,
                    "end_line":   end,
                }
            )

        return chunks

    def chunk_files(self, file_paths: list[str]) -> list[dict]:
        """Chunk a list of files and return all chunks concatenated."""
        all_chunks: list[dict] = []
        for path in file_paths:
            all_chunks.extend(self.chunk_file(path))
        logger.info(
            "PythonCodeChunker: %d chunks from %d files",
            len(all_chunks),
            len(file_paths),
        )
        return all_chunks
