"""Repo loader: clone or update a git repository and list its source files.

Responsibilities:
  1. clone_repo()       — clone the repo on first run; `git pull` on subsequent runs.
  2. list_source_files() — walk the repo tree and return paths of all supported files.
  3. load_repo()        — convenience method combining both steps.

Ignored directories:
  .git, __pycache__, node_modules, venv, .venv, dist, build, .mypy_cache, .pytest_cache
  These are excluded because they contain generated artefacts, not source code.
  Indexing them would pollute search results with dependency/build noise.

Supported file extensions:
  Python (.py), JS/TS (.js .ts .tsx .jsx), Go, Java, Ruby, Rust,
  Markdown, YAML, JSON, TOML, shell scripts.
  Adding a new extension only requires adding it to _SUPPORTED_EXTENSIONS.
"""
import logging
import os
import subprocess
from pathlib import Path

logger = logging.getLogger("code-assistant.repo_loader")

# Directories to skip entirely during the file walk.
# Using a set for O(1) membership checks.
_IGNORE_DIRS = {
    ".git",           # git internals — never source code
    "__pycache__",    # Python bytecode cache
    "node_modules",   # NPM dependencies — usually millions of files
    "venv",           # Python virtual environments
    ".venv",
    "dist",           # build output
    "build",
    ".mypy_cache",    # type-checker cache
    ".pytest_cache",  # test runner cache
}

# File extensions that can be indexed by one of the available chunkers.
# PythonCodeChunker handles .py; LineChunker handles everything else.
_SUPPORTED_EXTENSIONS = {
    ".py",                                    # Python (AST chunker)
    ".js", ".ts", ".tsx", ".jsx",             # JavaScript / TypeScript
    ".go", ".java", ".rb", ".rs",             # compiled / scripted languages
    ".md", ".yaml", ".yml",                   # documentation and config
    ".json", ".toml", ".sh",                  # more config and scripts
}


class RepoLoader:

    def __init__(self, base_dir: str = "data/repos"):
        """
        Args:
            base_dir: Local directory where repos are cloned to.
                      Each repo gets its own sub-directory: base_dir/{repo_name}/
        """
        self.base_dir = base_dir
        os.makedirs(self.base_dir, exist_ok=True)

    def clone_repo(self, repo_url: str) -> str:
        """Clone repo_url into base_dir, or `git pull` if already present.

        The repo name is extracted from the URL by taking the last path
        segment and stripping the optional ".git" suffix
        (e.g., "https://github.com/org/my-repo.git" → "my-repo").

        Returns the absolute local path to the repo directory.
        Raises subprocess.CalledProcessError if git fails.
        """
        # Strip trailing slash, take last segment, drop .git suffix
        repo_name = repo_url.rstrip("/").split("/")[-1].removesuffix(".git")
        repo_path = os.path.join(self.base_dir, repo_name)

        if os.path.exists(repo_path):
            # Repo already cloned — just pull the latest commits
            logger.info("Repo exists, pulling latest: %s", repo_name)
            subprocess.run(["git", "-C", repo_path, "pull"], check=True)
        else:
            logger.info("Cloning repo: %s → %s", repo_name, repo_path)
            subprocess.run(["git", "clone", repo_url, repo_path], check=True)

        return repo_path

    def list_source_files(self, repo_path: str) -> list[str]:
        """Walk repo_path and return paths of all indexable source files.

        Directories in _IGNORE_DIRS are pruned from the walk in-place
        (dirs[:] = [...]) so os.walk never descends into them, which is
        significantly faster than filtering after the fact on large repos.
        """
        files: list[str] = []
        for root, dirs, filenames in os.walk(repo_path):
            # Prune ignored dirs in-place to prevent os.walk from descending
            dirs[:] = [d for d in dirs if d not in _IGNORE_DIRS]

            for filename in filenames:
                ext = Path(filename).suffix.lower()
                if ext in _SUPPORTED_EXTENSIONS:
                    files.append(os.path.join(root, filename))
        return files

    def load_repo(self, repo_url: str) -> tuple[str, list[str]]:
        """Clone/pull a repo and return its path and list of source files.

        This is the main entry point used by RAGService.

        Returns:
            (repo_path, list_of_source_file_paths)
        """
        repo_path = self.clone_repo(repo_url)
        files     = self.list_source_files(repo_path)
        logger.info("Found %d indexable files in %s", len(files), repo_path)
        return repo_path, files
