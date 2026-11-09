#!/usr/bin/env python3
"""Collect first-publication merge facts for a static Journal build from Git history."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path

from .prepare_site import JOB_ID_RE, load_management_config, split_front_matter


# GitLab writes this subject on the merge commit it creates for an MR.
MERGE_SUBJECT_RE = re.compile(r"^Merge branch '(?P<source>[^']+)' into '(?P<target>[^']+)'$")
FIELD_SEPARATOR = "\x1f"


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args], check=False, capture_output=True, text=True, timeout=60,
    )
    if result.returncode:
        raise RuntimeError(f"git {args[0]} failed: {result.stderr.strip()}")
    return result.stdout


def merge_commits(repo: Path, target_branch: str) -> list[dict[str, str]]:
    """Return GitLab MR merge commits on the first-parent line of HEAD, oldest first."""
    if git(repo, "rev-parse", "--is-shallow-repository").strip() == "true":
        raise RuntimeError("Shallow clone hides older merges; fetch full history (GIT_DEPTH: 0)")
    output = git(
        repo, "log", "--first-parent", "--merges", "--reverse",
        f"--format=%H{FIELD_SEPARATOR}%an{FIELD_SEPARATOR}%cI{FIELD_SEPARATOR}%s", "HEAD",
    )
    merges = []
    for line in output.splitlines():
        sha, name, merged_at, subject = line.split(FIELD_SEPARATOR, 3)
        match = MERGE_SUBJECT_RE.match(subject)
        if match and match["target"] == target_branch:
            merges.append({"sha": sha, "name": name, "merged_at": merged_at, "source": match["source"]})
    return merges


def added_paths(repo: Path, sha: str) -> set[str]:
    # -z keeps non-ASCII document paths unquoted.
    output = git(repo, "diff", "-z", "--name-only", "--diff-filter=A", f"{sha}^1", sha)
    return set(filter(None, output.split("\0")))


def collect_publications(repo: Path, journal_root: Path, target_branch: str) -> dict[str, dict]:
    if not (journal_root / "documents").is_dir():
        raise ValueError(f"Missing documents directory under {journal_root}")
    documents: dict[str, str] = {}
    for file in sorted((journal_root / "documents").rglob("index.md")):
        _, metadata, _ = split_front_matter(file.read_text(encoding="utf-8"), file)
        job_id = str(metadata.get("job_id", ""))
        if not JOB_ID_RE.fullmatch(job_id) or job_id in documents:
            raise ValueError(f"Invalid or duplicate document job_id: {file}")
        # Repository paths are stable even when the input is a local snapshot.
        documents[job_id] = "operations/journal/" + file.relative_to(journal_root).as_posix()

    if not documents:
        return {}
    candidates: dict[str, list[dict]] = {key: [] for key in documents}
    for merge in merge_commits(repo, target_branch):
        branch = merge["source"]
        if not branch.startswith("docs/operation-log-") or branch.startswith("docs/operation-log-management-"):
            continue
        matches = [key for key in documents if branch == f"docs/operation-log-{key}"]
        # Historical publishing branches sometimes used shortened job IDs.
        # Verify actual file introduction rather than attributing a later edit.
        if not matches:
            paths = added_paths(repo, merge["sha"])
            matches = [key for key, path in documents.items() if path in paths]
        for key in matches:
            candidates[key].append(merge)

    return {
        key: {"name": matches[0]["name"], "merged_at": matches[0]["merged_at"]}
        for key, matches in candidates.items()
        if len(matches) == 1 and matches[0]["name"].strip()
    }


def main() -> None:
    config = load_management_config()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("operations/journal"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repo", type=Path, default=Path("."), help="Git checkout whose HEAD is the target branch")
    args = parser.parse_args()
    publications = collect_publications(args.repo, args.source, str(config["target_branch"]))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(publications, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"collected first-publication facts for {len(publications)} document(s)")


if __name__ == "__main__":
    main()
