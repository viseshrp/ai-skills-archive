#!/usr/bin/env python3

from __future__ import annotations

import argparse
import ast
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
from collections import defaultdict
from collections import deque
from pathlib import Path
from typing import Any
from urllib.parse import urlparse


REPO_ROOT = Path(__file__).resolve().parent.parent
CATALOG_DIR = REPO_ROOT / "catalog"
ARCHIVES_DIR = REPO_ROOT / "archives"
TEMP_DIR = Path(
    os.environ.get("AI_SKILLS_ARCHIVE_TMP_DIR") or tempfile.gettempdir()
) / "ai-skills-archive-sync"
SOURCES_FILE = CATALOG_DIR / "sources.json"
SKILLS_FILE = CATALOG_DIR / "skills.json"
DUPLICATES_FILE = CATALOG_DIR / "duplicates.json"
SOURCES_REPORT_FILE = CATALOG_DIR / "sources_report.json"
AUTOMATION_FILE = CATALOG_DIR / "automation.json"
AGENT_LOG_FILE = REPO_ROOT / "AGENT_LOG.md"
README_FILE = REPO_ROOT / "README.md"
CURATED_SKILLS_DIR = REPO_ROOT / "skills"

TEXT_EXTENSIONS = {
    ".cjs",
    ".cmd",
    ".css",
    ".dot",
    ".gif",
    ".html",
    ".jpeg",
    ".jpg",
    ".json",
    ".lua",
    ".md",
    ".mdx",
    ".mjs",
    ".js",
    ".pdf",
    ".png",
    ".py",
    ".setting",
    ".sh",
    ".svg",
    ".tex",
    ".ts",
    ".tsx",
    ".ps1",
    ".toml",
    ".txt",
    ".webp",
    ".yaml",
    ".yml",
}
FS_RETRY_ATTEMPTS = 30
FS_RETRY_DELAY_SECONDS = 0.5

PATH_TOKEN_RE = re.compile(
    r"(?P<path>(?:\.\.?/)?(?:[A-Za-z0-9._-]+/)+[A-Za-z0-9._-]+(?:\.(?:md|mdx|txt|json|ya?ml|toml|py|sh|ps1|js|mjs|cjs|ts|tsx|html|css|svg|png|jpg|jpeg|gif|webp|pdf|tex|dot|cmd))?)"
)
BARE_FILE_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9._/-])(?P<path>[A-Za-z0-9._-]+\.(?:md|mdx|txt|json|ya?ml|toml|py|sh|ps1|js|mjs|cjs|ts|tsx|html|css|svg|png|jpg|jpeg|gif|webp|pdf|tex|dot|cmd|lua|setting))"
    r"(?:(?![A-Za-z0-9._/-])|(?=\.(?:\s|$)))"
)
DIRECTORY_GLOB_TOKEN_RE = re.compile(
    r"(?P<path>(?:\.\.?/)?(?:[A-Za-z0-9._-]+/)+\*+(?:/\*+)*)"
)
SKILL_BASE_TOKEN_RE = re.compile(
    r"\$(?:SKILLBASE|\{SKILLBASE\})/(?P<path>[^\s\140'\"()]+)"
)
PACKAGE_PLACEHOLDER_RE = re.compile(
    r"`(?P<path>(?:scripts|references|assets|templates|examples|library|playbooks)/"
    r"[A-Za-z0-9._/<>-]*<[A-Za-z][A-Za-z0-9_-]*>[A-Za-z0-9._/<>-]*)`"
)
INLINE_DIRECTORY_RE = re.compile(
    r"`(?P<path>(?:\.\.?/)*(?:[A-Za-z0-9._-]+/)+)`"
)
JS_MODULE_DIRECTORY_RE = re.compile(
    r"\b(?:const|let|var)\s+(?P<name>[A-Za-z_$][\w$]*)\s*=\s*"
    r"(?:(?:path\.)?dirname\(\s*fileURLToPath\(\s*import\.meta\.url\s*\)\s*\)"
    r"|import\.meta\.dir\b)"
)
JS_MODULE_SUBDIR_RE = re.compile(
    r"""\bnew\s+URL\(\s*(['"])(?P<dir>(?:\./)?(?:[A-Za-z0-9_-][A-Za-z0-9._-]*/)+)\1"""
    r"\s*,\s*import\.meta\.url\s*\)"
)
JS_MODULE_PATH_RE = re.compile(
    r"\b(?:path\.)?(?:join|resolve)\(\s*(?P<base>[A-Za-z_$][\w$]*)\s*"
    r"(?P<segments>(?:,\s*(?:'[^'\\]*'|\"[^\"\\]*\")\s*)+)\)"
)
MD_LINK_RE = re.compile(r"\[[^\]]+\]\((?P<link>[^)]+)\)")
DECLARED_REPO_FILES_RE = re.compile(
    r"(?P<files>`[^`\n]+`"
    r"(?:(?:[ \t]*,[ \t]*(?:(?:and|or)[ \t]+)?|[ \t]+(?:and|or)[ \t]+)"
    r"`[^`\n]+`)*)[ \t]+in this repository\b"
)
NAME_RE = re.compile(r"^name:\s*[\"']?(.*?)[\"']?\s*$", re.MULTILINE)
DESC_RE = re.compile(r"^description:\s*[\"']?(.*?)[\"']?\s*$", re.MULTILINE)


def run(cmd: list[str], cwd: Path | None = None) -> str:
    result = subprocess.run(
        cmd,
        cwd=cwd,
        check=True,
        text=True,
        capture_output=True,
    )
    return result.stdout.strip()


def powershell_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def run_powershell(command: str) -> None:
    subprocess.run(
        ["powershell", "-NoProfile", "-Command", command],
        check=True,
        text=True,
        capture_output=True,
    )


def run_powershell_with_retry(command: str) -> None:
    last_error: subprocess.CalledProcessError | None = None
    for _ in range(FS_RETRY_ATTEMPTS):
        try:
            run_powershell(command)
            return
        except subprocess.CalledProcessError as exc:
            last_error = exc
            time.sleep(FS_RETRY_DELAY_SECONDS)
    if last_error is not None:
        raise last_error


def load_sources() -> list[dict[str, Any]]:
    return json.loads(SOURCES_FILE.read_text(encoding="utf-8"))


def ensure_dirs() -> None:
    for path in (CATALOG_DIR, ARCHIVES_DIR, TEMP_DIR):
        path.mkdir(parents=True, exist_ok=True)


def parse_repo_url(url: str) -> tuple[str, str]:
    parsed = urlparse(url)
    hostname = (parsed.hostname or "").lower()
    if hostname not in {"github.com", "www.github.com", "gist.github.com"}:
        raise ValueError(f"Unsupported GitHub URL: {url}")
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) < 2:
        raise ValueError(f"Unsupported GitHub URL: {url}")
    owner = parts[0]
    repo = parts[1]
    if repo.endswith(".git"):
        repo = repo[:-4]
    return owner, repo


def canonical_repo_url(url: str) -> str:
    parsed = urlparse(url)
    owner, repo = parse_repo_url(url)
    if (parsed.hostname or "").lower() == "gist.github.com":
        return f"https://gist.github.com/{owner}/{repo}"
    return f"https://github.com/{owner}/{repo}"


def repo_key(owner: str, repo: str) -> str:
    return f"{owner}__{repo}"


def repo_relpath(path: Path) -> str:
    return path.as_posix()


def clone_or_update(url: str, destination: Path) -> None:
    # Snapshots must match upstream blobs byte for byte, so never let a
    # machine-level core.autocrlf rewrite line endings on checkout.
    if destination.exists():
        run(["git", "config", "core.autocrlf", "false"], cwd=destination)
        run(["git", "fetch", "--depth", "1", "origin"], cwd=destination)
        default_branch = run(
            ["git", "symbolic-ref", "refs/remotes/origin/HEAD"],
            cwd=destination,
        ).split("/")[-1]
        run(["git", "checkout", default_branch], cwd=destination)
        run(["git", "reset", "--hard", f"origin/{default_branch}"], cwd=destination)
    else:
        run(
            ["git", "clone", "-c", "core.autocrlf=false", "--depth", "1", url, str(destination)]
        )


def mkdir_with_retry(path: Path) -> None:
    last_error: PermissionError | None = None
    for _ in range(FS_RETRY_ATTEMPTS):
        try:
            path.mkdir(parents=True, exist_ok=True)
            return
        except PermissionError as exc:
            last_error = exc
            time.sleep(FS_RETRY_DELAY_SECONDS)
    if os.name == "nt":
        run_powershell_with_retry(
            f"New-Item -ItemType Directory -Path {powershell_literal(str(path))} -Force | Out-Null"
        )
        return
    if last_error is not None:
        raise last_error


def unlink_with_retry(path: Path) -> None:
    last_error: PermissionError | None = None
    for _ in range(FS_RETRY_ATTEMPTS):
        try:
            if path.exists():
                os.chmod(path, stat.S_IWRITE)
                path.unlink()
            return
        except PermissionError as exc:
            last_error = exc
            time.sleep(FS_RETRY_DELAY_SECONDS)
    if os.name == "nt":
        run_powershell_with_retry(
            f"if (Test-Path -LiteralPath {powershell_literal(str(path))}) "
            f"{{ Remove-Item -LiteralPath {powershell_literal(str(path))} -Force }}"
        )
        return
    if last_error is not None:
        raise last_error


def copy_file_with_retry(source: Path, destination: Path) -> None:
    last_error: PermissionError | None = None
    for _ in range(FS_RETRY_ATTEMPTS):
        try:
            shutil.copy2(source, destination)
            return
        except PermissionError as exc:
            last_error = exc
            time.sleep(FS_RETRY_DELAY_SECONDS)
    if os.name == "nt":
        run_powershell_with_retry(
            f"Copy-Item -LiteralPath {powershell_literal(str(source))} "
            f"-Destination {powershell_literal(str(destination))} -Force"
        )
        return
    if last_error is not None:
        raise last_error


def write_text_file(path: Path, content: str) -> None:
    temp_dir = TEMP_DIR / "_workspace_writes"
    mkdir_with_retry(temp_dir)
    temp_path = temp_dir / (
        hashlib.sha256(str(path).encode("utf-8")).hexdigest() + (path.suffix or ".tmp")
    )
    # Generated files use LF on every OS so reruns do not rewrite them.
    temp_path.write_text(content, encoding="utf-8", newline="\n")
    mkdir_with_retry(path.parent)
    copy_file_with_retry(temp_path, path)


def copy_selected_files(source: Path, destination: Path, selected_files: set[Path]) -> dict[str, int]:
    mkdir_with_retry(destination)
    existing_files = {
        path.relative_to(destination)
        for path in destination.rglob("*")
        if path.is_file()
    }

    for stale_path in sorted(existing_files - selected_files):
        unlink_with_retry(destination / stale_path)

    for relative_path in sorted(selected_files):
        target_file = destination / relative_path
        mkdir_with_retry(target_file.parent)
        copy_file_with_retry(source / relative_path, target_file)

    existing_dirs = sorted(
        (path for path in destination.rglob("*") if path.is_dir()),
        key=lambda path: len(path.parts),
        reverse=True,
    )
    for directory in existing_dirs:
        try:
            directory.rmdir()
        except OSError:
            continue

    directories = {path.parent for path in selected_files if path.parent != Path(".")}
    return {"files": len(selected_files), "directories": len(directories)}


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_text_if_possible(path: Path) -> str | None:
    if path.suffix.lower() not in TEXT_EXTENSIONS and path.name != "SKILL.md":
        # Executable companions may have no suffix but still import local files.
        with path.open("rb") as handle:
            if handle.read(2) != b"#!":
                return None
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return None


def normalize_reference(candidate: str) -> str:
    return candidate.strip().strip("'\"`").split("#", 1)[0].split("?", 1)[0].rstrip(".,:;")


def has_exact_path_case(path: Path, repo_root: Path) -> bool:
    """Match Git path spelling on case-insensitive and case-sensitive hosts."""
    try:
        relative = path.relative_to(repo_root)
        current = repo_root
        for part in relative.parts:
            if part not in os.listdir(current):
                return False
            current = current / part
        return True
    except (ValueError, FileNotFoundError, NotADirectoryError):
        return False


def resolve_local_reference(base_path: Path, repo_root: Path, candidate: str) -> Path | None:
    candidate = normalize_reference(candidate)
    if not candidate or candidate.startswith(("http://", "https://", "#", "mailto:", "data:")):
        return None

    repo_root = repo_root.resolve()
    resolved = (base_path.parent / candidate).resolve()
    try:
        resolved.relative_to(repo_root)
    except ValueError:
        return None
    if (
        not resolved.exists() or not resolved.is_file() or ".git" in resolved.parts
        or not has_exact_path_case(resolved, repo_root)
    ):
        return None
    return resolved


def expand_local_directory_glob(
    base_path: Path, repo_root: Path, candidate: str
) -> list[Path]:
    candidate = normalize_reference(candidate)
    if not candidate or Path(candidate).is_absolute() or ":" in candidate:
        return []
    directory_parts: list[str] = []
    for part in Path(candidate).parts:
        if "*" in part:
            break
        directory_parts.append(part)
    if not directory_parts:
        return []

    repo_root = repo_root.resolve()
    directory = (base_path.parent / Path(*directory_parts)).resolve()
    try:
        directory.relative_to(repo_root)
    except ValueError:
        return []
    if (
        directory == repo_root or not directory.is_dir() or ".git" in directory.parts
        or not has_exact_path_case(directory, repo_root)
    ):
        return []

    expanded: list[Path] = []
    for path in directory.rglob("*"):
        if not path.is_file() or path.is_symlink() or ".git" in path.parts:
            continue
        resolved = path.resolve()
        try:
            resolved.relative_to(repo_root)
        except ValueError:
            continue
        expanded.append(resolved)
    return sorted(expanded)


def extract_module_relative_refs(
    path: Path, repo_root: Path, content: str
) -> list[Path]:
    # Resolve only literal paths anchored to the current JS module. Never execute
    # upstream code or infer a dynamic cwd, environment variable, or expression.
    if path.suffix.lower() not in {".js", ".mjs", ".cjs", ".ts", ".tsx"}:
        return []
    module_bases = {"__dirname"}
    module_bases.update(
        match.group("name") for match in JS_MODULE_DIRECTORY_RE.finditer(content)
    )
    found: set[Path] = set()
    for match in JS_MODULE_SUBDIR_RE.finditer(content):
        candidate = match.group("dir")
        directory = path.parent / candidate
        if directory.resolve() == directory:
            found.update(expand_local_directory_glob(path, repo_root, candidate))
    for match in JS_MODULE_PATH_RE.finditer(content):
        if match.group("base") not in module_bases:
            continue
        parts = re.findall(r"['\"]([^'\"]*)['\"]", match.group("segments"))
        if any(Path(part).is_absolute() for part in parts):
            continue
        candidate = Path(*parts).as_posix()
        resolved = resolve_local_reference(path, repo_root, candidate)
        if resolved is not None:
            found.add(resolved)
        else:
            found.update(expand_local_directory_glob(path, repo_root, candidate))
    return sorted(found)


def extract_python_import_refs(
    path: Path, repo_root: Path, content: str
) -> list[Path]:
    first_line = content.split("\n", 1)[0]
    if path.suffix != ".py" and not (
        first_line.startswith("#!") and "python" in first_line
    ):
        return []
    try:
        module = ast.parse(content)
    except SyntaxError:
        return []

    # Read literal imports without loading upstream modules. Absolute imports
    # use only this script's directory; never guess a source-root/sys.path base.
    found: set[Path] = set()

    def add_module(base: Path, parts: list[str]) -> None:
        candidates = [Path(*parts).with_suffix(".py")] if parts else []
        candidates.extend(
            Path(*parts[:index]) / "__init__.py"
            for index in range(1, len(parts) + 1)
        )
        if not parts:
            candidates.append(Path("__init__.py"))
        for candidate in candidates:
            resolved = resolve_local_reference(
                base / "__imports__.py", repo_root, str(candidate)
            )
            if resolved is not None:
                found.add(resolved)

    for node in ast.walk(module):
        if isinstance(node, ast.Import):
            for alias in node.names:
                add_module(path.parent, alias.name.split("."))
        elif isinstance(node, ast.ImportFrom):
            base = path.parent
            for _ in range(max(0, node.level - 1)):
                base = base.parent
            parts = node.module.split(".") if node.module else []
            add_module(base, parts)
            for alias in node.names:
                if alias.name != "*":
                    add_module(base, parts + [alias.name])
    return sorted(found)


def extract_skill_base_refs(
    path: Path, repo_root: Path, skill_root: Path
) -> list[Path]:
    content = read_text_if_possible(path)
    if content is None:
        return []

    repo_root = repo_root.resolve()
    skill_root = skill_root.resolve()
    found: set[Path] = set()
    for match in SKILL_BASE_TOKEN_RE.finditer(content):
        candidate = normalize_reference(match.group("path"))
        resolved = resolve_local_reference(
            skill_root / "SKILL.md", repo_root, candidate
        )
        if resolved is not None:
            found.add(resolved)
            continue

        # Source-declared placeholders name a bounded set of local companions.
        pattern = re.sub(r"<[A-Za-z][A-Za-z0-9_-]*>", "*", candidate)
        pattern = re.sub(r"(?<=/)[A-Z][A-Z0-9_]+(?=\.[A-Za-z0-9]+$)", "*", pattern)
        if not pattern or Path(pattern).is_absolute() or "*" not in pattern:
            continue
        prefix_parts: list[str] = []
        for part in Path(pattern).parts:
            if "*" in part:
                break
            prefix_parts.append(part)
        prefix = (skill_root / Path(*prefix_parts)).resolve()
        try:
            prefix.relative_to(repo_root)
        except ValueError:
            continue
        if ".git" in prefix.parts:
            continue

        for matched in skill_root.glob(pattern):
            paths = matched.rglob("*") if matched.is_dir() else [matched]
            for target in paths:
                if not target.is_file() or target.is_symlink():
                    continue
                resolved = target.resolve()
                try:
                    resolved.relative_to(repo_root)
                except ValueError:
                    continue
                if ".git" not in resolved.parts:
                    found.add(resolved)
    return sorted(found)


def extract_local_file_refs(
    path: Path, repo_root: Path, skill_root: Path | None = None
) -> list[Path]:
    content = read_text_if_possible(path)
    if content is None:
        return []

    skill_root = skill_root or path.parent

    def reference_bases(candidate: str) -> list[Path]:
        bases = [path]
        parts = Path(candidate).parts
        # Linked guides often keep paths relative to their skill package.
        # Explicit ../ paths retain their original, containing-file anchor.
        if parts and parts[0] in {
            "scripts", "references", "assets", "templates", "examples",
            "library", "playbooks",
        }:
            bases.append(skill_root / "SKILL.md")
        # Linked guides may invoke a tool relative to the skill directory.
        if parts and parts[0] == "tools" and ".." not in parts:
            tool = skill_root / candidate
            if tool.resolve() == tool and tool.is_file():
                bases.append(skill_root / "SKILL.md")
        # Fully named skill paths can instead be anchored at the source root.
        if len(parts) >= 3 and parts[0] != ".." and "skills" in parts[:-2]:
            bases.append(repo_root / "SKILL.md")
        # Top-level skill packages may share source-owned scripts/resources.
        # This applies only to literal files, not directory-glob expansion or
        # arbitrary target-project paths such as docs/ and src/.
        if (
            len(parts) >= 2
            and parts[0] in {"shared", "scripts"}
            and skill_root.resolve().parent == repo_root.resolve()
        ):
            bases.append(repo_root / "SKILL.md")
        return list(dict.fromkeys(bases))

    found: set[Path] = set(extract_skill_base_refs(path, repo_root, skill_root))
    found.update(extract_module_relative_refs(path, repo_root, content))
    found.update(extract_python_import_refs(path, repo_root, content))

    # Explicit source declarations can name files outside the skill package.
    # Never infer source-root anchors for generic target-project inventories,
    # installed paths, or whole directories.
    for declaration in DECLARED_REPO_FILES_RE.finditer(content):
        for candidate in re.findall(r"`([^`\n]+)`", declaration.group("files")):
            candidate_path = Path(normalize_reference(candidate))
            if candidate_path.is_absolute() or len(candidate_path.parts) < 2:
                continue
            resolved = resolve_local_reference(
                repo_root / "SKILL.md", repo_root, candidate
            )
            if resolved is not None:
                found.add(resolved)

    for pattern, group in (
        (MD_LINK_RE, "link"), (PATH_TOKEN_RE, "path"), (BARE_FILE_TOKEN_RE, "path")
    ):
        for match in pattern.finditer(content):
            candidate = match.group(group)
            bases = reference_bases(candidate)
            # Module tables can name Markdown files in references/ by
            # basename. Prefer a sibling and never search other packages.
            if (
                pattern is BARE_FILE_TOKEN_RE
                and path.name.lower() == "skill.md"
                and path.parent == skill_root
                and candidate.endswith(".md")
                and match.start() > 0
                and content[match.start() - 1:match.end() + 1] == f"`{candidate}`"
            ):
                module = skill_root / "references" / candidate
                if module.resolve() == module:
                    bases.append(module)
            for base in bases:
                resolved = resolve_local_reference(base, repo_root, candidate)
                if resolved is not None:
                    found.add(resolved)
                    break
                if pattern is MD_LINK_RE:
                    # A named example/template directory is part of its skill
                    # package. A link to a sibling application or repository
                    # directory is not a request to mirror that whole tree.
                    directory = (base.parent / normalize_reference(candidate)).resolve()
                    if not directory.is_relative_to(skill_root.resolve()):
                        continue
                    expanded = expand_local_directory_glob(base, repo_root, candidate)
                    if expanded:
                        found.update(expanded)
                        break

    # A linked guide can name example directories in inline code. Only
    # expand local package examples, never arbitrary project inventories.
    if path.name != "SKILL.md" and path.suffix.lower() in {".md", ".mdx"}:
        for match in INLINE_DIRECTORY_RE.finditer(content):
            candidate = match.group("path")
            directory = path.parent / candidate
            if directory.name != "examples" or ".." in directory.parts:
                continue
            if directory.resolve() != directory or not directory.is_relative_to(skill_root):
                continue
            found.update(expand_local_directory_glob(path, repo_root, candidate))

    patterns = [DIRECTORY_GLOB_TOKEN_RE]
    if path.name == "SKILL.md":
        patterns.append(INLINE_DIRECTORY_RE)
    for pattern in patterns:
        for match in pattern.finditer(content):
            candidate = match.group("path")
            # A bare directory example must not fall back to an unrelated
            # repository-root directory with the same name.
            bases = [path]
            if Path(candidate).parts[0] in {
                "scripts", "references", "assets", "templates", "examples",
                "library", "playbooks",
            }:
                bases.append(skill_root / "SKILL.md")
            for base in dict.fromkeys(bases):
                expanded = expand_local_directory_glob(base, repo_root, candidate)
                if expanded:
                    found.update(expanded)
                    break

    # A skill may name its package files through a placeholder, such as
    # `playbooks/<title>.md`. That declares every matching file in the
    # skill's own package directory, never anything outside it.
    resolved_repo_root = repo_root.resolve()
    for match in PACKAGE_PLACEHOLDER_RE.finditer(content):
        pattern = re.sub(r"<[A-Za-z][A-Za-z0-9_-]*>", "*", match.group("path"))
        if ".." in Path(pattern).parts:
            continue
        for target in skill_root.glob(pattern):
            if not target.is_file() or target.is_symlink():
                continue
            resolved = target.resolve()
            if (
                resolved.is_relative_to(resolved_repo_root)
                and ".git" not in resolved.parts
            ):
                found.add(resolved)

    return sorted(found)


def collect_related_files(start_path: Path, repo_root: Path) -> list[str]:
    start_path = start_path.resolve()
    repo_root = repo_root.resolve()
    queue: deque[Path] = deque([start_path])
    visited_text_files: set[Path] = set()
    related_files: set[Path] = set()

    while queue:
        current = queue.popleft()
        if current in visited_text_files:
            continue
        visited_text_files.add(current)
        for linked_path in extract_local_file_refs(
            current, repo_root, start_path.parent
        ):
            if linked_path == start_path:
                continue
            if linked_path not in related_files:
                related_files.add(linked_path)
            if read_text_if_possible(linked_path) is not None:
                queue.append(linked_path)

    return sorted(repo_relpath(path.relative_to(repo_root)) for path in related_files)


def parse_skill_metadata(skill_path: Path) -> tuple[str, str]:
    content = skill_path.read_text(encoding="utf-8")
    name_match = NAME_RE.search(content)
    desc_match = DESC_RE.search(content)
    skill_name = name_match.group(1).strip() if name_match else skill_path.parent.name
    description = desc_match.group(1).strip() if desc_match else ""
    return skill_name, description


def build_curated_skill_records() -> list[dict[str, Any]]:
    if not CURATED_SKILLS_DIR.exists():
        return []

    skill_records: list[dict[str, Any]] = []
    for skill_path in sorted(CURATED_SKILLS_DIR.rglob("SKILL.md")):
        relative_skill_path = skill_path.relative_to(REPO_ROOT)
        related_paths = collect_related_files(skill_path, REPO_ROOT)
        skill_name, description = parse_skill_metadata(skill_path)
        skill_text = skill_path.read_text(encoding="utf-8")
        skill_records.append(
            {
                "source_repo": "viseshrp/ai-skills-archive (curated)",
                "repo_key": "curated",
                "skill_name": skill_name,
                "description": description,
                "path": repo_relpath(relative_skill_path),
                "relative_directory": repo_relpath(relative_skill_path.parent),
                "sha256": hashlib.sha256(skill_text.encode("utf-8")).hexdigest(),
                "linked_local_files": related_paths,
            }
        )
    return skill_records


def collect_companion_dir_files(source: dict[str, Any], clone_dir: Path) -> set[Path]:
    """Return every file under the directories a source registers as companions.

    Some skills load their corpus through a published command instead of a local
    link, so reference tracing cannot find it. `companion_dirs` in
    `catalog/sources.json` names those repository-relative directories.
    """
    clone_root = clone_dir.resolve()
    found: set[Path] = set()
    for companion_dir in source.get("companion_dirs", []):
        if not isinstance(companion_dir, str) or not companion_dir:
            raise ValueError(f"Companion directory must be a path: {companion_dir!r}")
        relative = Path(companion_dir)
        if relative.is_absolute() or ".." in relative.parts or ".git" in relative.parts:
            raise ValueError(f"Unsafe companion directory: {companion_dir!r}")
        directory = clone_dir / relative
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError(f"Missing or unsafe companion directory: {directory}")
        for path in directory.rglob("*"):
            if not path.is_file() or path.is_symlink() or ".git" in path.parts:
                continue
            # Reject a file that a symlinked parent places outside the clone.
            found.add(path.resolve().relative_to(clone_root))
    return found


def has_skill_frontmatter(path: Path) -> bool:
    try:
        content = path.read_text(encoding="utf-8-sig")
    except (UnicodeDecodeError, OSError):
        return False
    if not content.startswith("---"):
        return False
    end = content.find("\n---", 3)
    if end == -1:
        return False
    frontmatter = content[3:end]
    return bool(NAME_RE.search(frontmatter) and DESC_RE.search(frontmatter))


def discover_skill_files(clone_dir: Path) -> list[Path]:
    """Find skill files by explicit name comparison so every OS agrees.

    Matches `SKILL.md` in any letter case. A source may also ship per-host
    variants named `skill-<host>.md` beside its `skill.md`; those count as
    skills when they carry skill frontmatter (name and description). A
    `skill-*.md` file with no sibling `skill.md` is not a skill.
    """
    found: set[Path] = set()
    for path in clone_dir.rglob("*"):
        if (
            path.name.lower() != "skill.md"
            or ".git" in path.parts
            or path.is_symlink()
            or not path.is_file()
        ):
            continue
        found.add(path)
        for sibling in path.parent.iterdir():
            lowered = sibling.name.lower()
            if (
                lowered.startswith("skill-")
                and lowered.endswith(".md")
                and sibling.is_file()
                and not sibling.is_symlink()
                and has_skill_frontmatter(sibling)
            ):
                found.add(sibling)
    return sorted(found)


def build_repo_report(source: dict[str, Any], clone_dir: Path, archive_root: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    owner, repo = parse_repo_url(source["url"])
    branch = run(["git", "branch", "--show-current"], cwd=clone_dir)
    commit = run(["git", "rev-parse", "HEAD"], cwd=clone_dir)
    commit_date = run(["git", "show", "-s", "--format=%cI", "HEAD"], cwd=clone_dir)
    snapshot_dir = archive_root / "snapshot"
    source_skill_paths = discover_skill_files(clone_dir)

    selected_files: set[Path] = set()
    skill_records: list[dict[str, Any]] = []
    for skill_path in source_skill_paths:
        relative_skill_path = skill_path.relative_to(clone_dir)
        related_paths = collect_related_files(skill_path, clone_dir)
        selected_files.add(relative_skill_path)
        selected_files.update(Path(path) for path in related_paths)
        skill_name, description = parse_skill_metadata(skill_path)
        skill_text = skill_path.read_text(encoding="utf-8")
        skill_records.append(
            {
                "source_repo": f"{owner}/{repo}",
                "repo_key": repo_key(owner, repo),
                "skill_name": skill_name,
                "description": description,
                "path": repo_relpath(relative_skill_path),
                "relative_directory": repo_relpath(relative_skill_path.parent),
                "sha256": hashlib.sha256(skill_text.encode("utf-8")).hexdigest(),
                "linked_local_files": related_paths,
            }
        )

    selected_files.update(collect_companion_dir_files(source, clone_dir))
    counts = copy_selected_files(clone_dir, snapshot_dir, selected_files)
    license_files: dict[str, str] = {}
    for license_name in source.get("license_files", []):
        if (
            not isinstance(license_name, str)
            or Path(license_name).name != license_name
            or license_name in {"archive.json", "snapshot"}
        ):
            raise ValueError(f"License must be a root-level file: {license_name!r}")
        license_path = clone_dir / license_name
        if not license_path.is_file() or license_path.is_symlink():
            raise ValueError(f"Missing or unsafe license file: {license_path}")
        copy_file_with_retry(license_path, archive_root / license_name)
        license_files[license_name] = file_sha256(license_path)

    all_files = [path for path in snapshot_dir.rglob("*") if path.is_file()]
    report = {
        "owner": owner,
        "repo": repo,
        "repo_key": repo_key(owner, repo),
        "url": source["url"],
        "notes": source.get("notes", ""),
        "default_branch": branch,
        "commit": commit,
        "commit_date": commit_date,
        "archived_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "archive_path": repo_relpath(archive_root.relative_to(REPO_ROOT)),
        "snapshot_path": repo_relpath(snapshot_dir.relative_to(REPO_ROOT)),
        "file_count": counts["files"],
        "directory_count": counts["directories"],
        "skill_count": len(skill_records),
        "snapshot_mode": "skills-and-related-files-only",
        "skill_paths": [record["path"] for record in skill_records],
        "all_text_file_hashes": {
            repo_relpath(path.relative_to(snapshot_dir)): file_sha256(path)
            for path in all_files
            if read_text_if_possible(path) is not None
        },
    }
    if license_files:
        report["license_files"] = license_files
    if source.get("companion_dirs"):
        report["companion_dirs"] = list(source["companion_dirs"])
    return report, skill_records


def build_duplicate_report(skill_records: list[dict[str, Any]]) -> dict[str, Any]:
    by_sha: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_name: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for record in skill_records:
        by_sha[record["sha256"]].append(record)
        by_name[record["skill_name"]].append(record)

    exact_duplicates = []
    for sha, items in sorted(by_sha.items()):
        if len(items) < 2:
            continue
        exact_duplicates.append(
            {
                "sha256": sha,
                "count": len(items),
                "locations": [
                    {
                        "source_repo": item["source_repo"],
                        "path": item["path"],
                    }
                    for item in items
                ],
            }
        )

    repeated_names = []
    for name, items in sorted(by_name.items()):
        if len(items) < 2:
            continue
        repeated_names.append(
            {
                "skill_name": name,
                "count": len(items),
                "locations": [
                    {
                        "source_repo": item["source_repo"],
                        "path": item["path"],
                        "sha256": item["sha256"],
                    }
                    for item in items
                ],
            }
        )

    return {
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "exact_skill_duplicates": exact_duplicates,
        "duplicate_skill_names": repeated_names,
    }


def append_agent_log(
    message: str,
    repo_reports: list[dict[str, Any]],
    skill_records: list[dict[str, Any]],
    duplicate_report: dict[str, Any],
    source_verb: str = "Synced",
) -> None:
    timestamp = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")
    exact_duplicate_count = len(duplicate_report["exact_skill_duplicates"])
    duplicate_name_count = len(duplicate_report["duplicate_skill_names"])
    lines = [
        f"## {timestamp}",
        "",
        f"- Action: {message}",
        f"- Sources {source_verb.lower()}: {len(repo_reports)}",
        f"- Skills indexed: {len(skill_records)}",
        f"- Exact duplicate groups: {exact_duplicate_count}",
        f"- Repeated skill names: {duplicate_name_count}",
    ]
    for report in repo_reports:
        lines.append(
            f"- {source_verb} `{report['repo_key']}` at commit `{report['commit'][:12]}` with {report['skill_count']} skills and {report['file_count']} files."
        )
    existing = (
        AGENT_LOG_FILE.read_text(encoding="utf-8")
        if AGENT_LOG_FILE.exists()
        else "# Agent Log\n\n"
    )
    write_text_file(
        AGENT_LOG_FILE,
        existing.rstrip() + "\n\n" + "\n".join(lines) + "\n",
    )


def render_readme(repo_reports: list[dict[str, Any]], skill_records: list[dict[str, Any]], duplicate_report: dict[str, Any]) -> str:
    lines = [
        "# AI Skills Archive",
        "",
        "A self-contained archive of popular AI skill repositories and gists from GitHub, plus maintained adaptations of selected skills.",
        "",
        "This repository stores reduced snapshots that keep every discovered `SKILL.md` plus recursively linked local resources, records upstream source metadata, maintains clearly attributed adaptations under `skills/`, and flags duplicate skills so the collection can grow without losing provenance.",
        "",
        "## Goals",
        "",
        "- Preserve upstream AI skill repositories in a self-contained, skill-focused layout.",
        "- Maintain selected adapted skills without modifying provenance-preserving upstream snapshots.",
        "- Track source URLs, archived commits, and sync timestamps.",
        "- Index every discovered skill file with links back to the archived snapshot.",
        "- Flag exact duplicate skill content and repeated skill names.",
        "- Support repeatable weekly refreshes and future source additions.",
        "",
        "## Repository Layout",
        "",
        "- `archives/<owner>__<repo>/snapshot/`: reduced snapshot containing only `SKILL.md` files and recursively related local resources, excluding upstream `.git` history and unrelated repo files.",
        "- `archives/<owner>__<repo>/archive.json`: metadata for the archived snapshot.",
        "- `skills/<skill-name>/`: locally maintained adaptations with source and license attribution.",
        "- `catalog/sources.json`: source registry used by the sync script.",
        "- `catalog/sources_report.json`: generated sync metadata for each source.",
        "- `catalog/skills.json`: generated skill index.",
        "- `catalog/duplicates.json`: generated duplicate report.",
        "- `scripts/sync_sources.py`: refresh/import script for all registered sources.",
        "- `AGENT_LOG.md`: append-only operational log.",
        "",
        "## Source Repositories and Gists",
        "",
    ]

    for report in repo_reports:
        lines.extend(
            [
                f"- [{report['owner']}/{report['repo']}]({report['url']})",
                f"  - Archived commit: `{report['commit']}`",
                f"  - Snapshot: [`{report['snapshot_path']}`]({report['snapshot_path']})",
                f"  - Skills discovered: {report['skill_count']}",
                f"  - Files retained in reduced snapshot: {report['file_count']}",
            ]
        )
        for license_name in report.get("license_files", {}):
            license_link = f"{report['archive_path']}/{license_name}"
            lines.append(f"  - Upstream license: [`{license_name}`]({license_link})")
        for companion_dir in report.get("companion_dirs", []):
            companion_link = f"{report['snapshot_path']}/{companion_dir}"
            lines.append(
                f"  - Registered companion directory: [`{companion_dir}`]({companion_link})"
            )

    curated_skills = [
        record for record in skill_records if record["repo_key"] == "curated"
    ]
    lines.extend(
        [
            "",
            "## Curated Adaptations",
            "",
            "These skills are maintained in this repository rather than inside an upstream snapshot. Each package records its upstream source and license.",
            "",
        ]
    )
    for record in curated_skills:
        lines.append(
            f"- `{record['skill_name']}`: [`{record['path']}`]({record['path']}): {record['description']}"
        )
    if not curated_skills:
        lines.append("- No curated adaptations are currently maintained.")

    lines.extend(
        [
            "",
            "## Generated Reports",
            "",
            "- [`catalog/sources_report.json`](catalog/sources_report.json): per-source archive metadata, commits, counts, and file hashes.",
            "- [`catalog/skills.json`](catalog/skills.json): discovered skills with source provenance and linked local resources.",
            "- [`catalog/duplicates.json`](catalog/duplicates.json): exact duplicate content groups and repeated skill names.",
            "- [`catalog/automation.json`](catalog/automation.json): recorded weekly automation intent and command.",
            "",
            "## Skill Catalog",
            "",
        ]
    )

    for report in repo_reports:
        lines.append(f"### {report['owner']}/{report['repo']}")
        repo_skills = [record for record in skill_records if record["repo_key"] == report["repo_key"]]
        for record in repo_skills:
            skill_link = f"{report['snapshot_path']}/{record['path']}"
            lines.append(f"- `{record['skill_name']}`: [`{record['path']}`]({skill_link})")
        if not repo_skills:
            lines.append("- No `SKILL.md` files detected.")
        lines.append("")

    lines.extend(
        [
            "## Duplicate Tracking",
            "",
            f"- Exact duplicate groups: {len(duplicate_report['exact_skill_duplicates'])}",
            f"- Repeated skill names: {len(duplicate_report['duplicate_skill_names'])}",
            "- Full report: [`catalog/duplicates.json`](catalog/duplicates.json)",
            "",
            "## Add A Source",
            "",
            "When you provide a new GitHub repository or gist URL, add it with:",
            "",
            "```bash",
            "python3 scripts/sync_sources.py add https://github.com/owner/repo",
            "python3 scripts/sync_sources.py add https://gist.github.com/owner/gist-id",
            "```",
            "",
            "That command updates `catalog/sources.json`, refreshes every registered source, rebuilds the indexes, and appends a new entry to `AGENT_LOG.md`.",
            "",
            "## Weekly Refresh",
            "",
            "Use `python3 scripts/sync_sources.py` to refresh every registered source. The weekly automation in Codex is configured for Sunday at 3:00 PM America/New_York and appends an entry to `AGENT_LOG.md` every time it updates the archive.",
        ]
    )

    return "\n".join(lines) + "\n"


def write_archive_metadata(report: dict[str, Any]) -> None:
    archive_dir = REPO_ROOT / report["archive_path"]
    write_text_file(
        archive_dir / "archive.json",
        json.dumps(report, indent=2) + "\n",
    )


def sync_sources(log_note: str) -> None:
    ensure_dirs()
    sources = load_sources()
    repo_reports: list[dict[str, Any]] = []
    skill_records: list[dict[str, Any]] = []

    for source in sources:
        owner, repo = parse_repo_url(source["url"])
        key = repo_key(owner, repo)
        clone_dir = TEMP_DIR / key
        archive_root = ARCHIVES_DIR / key
        clone_or_update(source["url"], clone_dir)
        report, repo_skills = build_repo_report(source, clone_dir, archive_root)
        write_archive_metadata(report)
        repo_reports.append(report)
        skill_records.extend(repo_skills)

    skill_records.extend(build_curated_skill_records())

    duplicate_report = build_duplicate_report(skill_records)

    write_text_file(
        SOURCES_REPORT_FILE,
        json.dumps(repo_reports, indent=2) + "\n",
    )
    write_text_file(
        SKILLS_FILE,
        json.dumps(skill_records, indent=2) + "\n",
    )
    write_text_file(
        DUPLICATES_FILE,
        json.dumps(duplicate_report, indent=2) + "\n",
    )
    write_text_file(
        README_FILE,
        render_readme(repo_reports, skill_records, duplicate_report),
    )
    append_agent_log(log_note, repo_reports, skill_records, duplicate_report)


def reindex_curated_skills(log_note: str) -> None:
    ensure_dirs()
    repo_reports = json.loads(SOURCES_REPORT_FILE.read_text(encoding="utf-8"))
    existing_skill_records = json.loads(SKILLS_FILE.read_text(encoding="utf-8"))
    skill_records = [
        record for record in existing_skill_records if record["repo_key"] != "curated"
    ]
    skill_records.extend(build_curated_skill_records())
    duplicate_report = build_duplicate_report(skill_records)

    write_text_file(
        SKILLS_FILE,
        json.dumps(skill_records, indent=2) + "\n",
    )
    write_text_file(
        DUPLICATES_FILE,
        json.dumps(duplicate_report, indent=2) + "\n",
    )
    write_text_file(
        README_FILE,
        render_readme(repo_reports, skill_records, duplicate_report),
    )
    append_agent_log(
        log_note,
        repo_reports,
        skill_records,
        duplicate_report,
        source_verb="Referenced",
    )


def add_sources(urls: list[str]) -> None:
    sources = load_sources()
    existing_urls = {source["url"] for source in sources}
    added = False
    for url in urls:
        canonical_url = canonical_repo_url(url)
        if canonical_url in existing_urls:
            continue
        sources.append(
            {
                "url": canonical_url,
                "notes": f"Added with scripts/sync_sources.py add from {url}.",
            }
        )
        added = True
    if added:
        write_text_file(SOURCES_FILE, json.dumps(sources, indent=2) + "\n")


def write_automation_manifest() -> None:
    payload = {
        "name": "Weekly AI Skills Refresh",
        "schedule_local_time": "Every Sunday at 3:00 PM America/New_York",
        "purpose": "Refresh archived skill repositories, regenerate indexes, and append to AGENT_LOG.md.",
        "command": "python3 scripts/sync_sources.py --log-note 'Weekly automation refresh'",
        "branch_policy": "Continue with dirty owner work and preserve its files and index; use an isolated remote-aligned publication checkout when needed; commit and push only validated job-owned changes to origin/main and verify the live remote SHA.",
    }
    write_text_file(AUTOMATION_FILE, json.dumps(payload, indent=2) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command")

    add_parser = subparsers.add_parser("add")
    add_parser.add_argument("urls", nargs="+")
    subparsers.add_parser("reindex-curated")

    parser.add_argument(
        "--log-note",
        default="Manual sync run",
        help="Text appended to the agent log for this sync run.",
    )

    args = parser.parse_args()
    ensure_dirs()
    write_automation_manifest()

    if args.command == "add":
        add_sources(args.urls)
        sync_sources(f"Added source(s): {', '.join(args.urls)}")
        return

    if args.command == "reindex-curated":
        reindex_curated_skills(args.log_note)
        return

    sync_sources(args.log_note)


if __name__ == "__main__":
    main()
