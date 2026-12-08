"""Verify pinned Git objects and report citations without checking out a worktree."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


HERE = Path(__file__).resolve().parent
REPO_NAME = r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+"
COMMIT = r"[a-f0-9]{40}"
SOURCE_LINK = re.compile(
    rf"https://github\.com/(?P<repository>{REPO_NAME})/blob/"
    rf"(?P<commit>{COMMIT})/(?P<path>[^)#\s]+)#L(?P<start>\d+)-L(?P<end>\d+)\)"
)
GIT_ENV = {
    **os.environ,
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_TERMINAL_PROMPT": "0",
}


def git(*args, git_dir=None):
    command = ["git", "-c", f"core.hooksPath={os.devnull}", "-c", "credential.helper="]
    if git_dir is not None:
        command.extend(["--git-dir", str(git_dir)])
    return subprocess.run(
        [*command, *args], check=True, capture_output=True, env=GIT_ENV, timeout=120
    ).stdout


def verify(directory, sources, links, fetch):
    for repository, source in sources.items():
        commit = source["commit"]
        if not re.fullmatch(REPO_NAME, repository) or not re.fullmatch(COMMIT, commit):
            raise ValueError(f"Invalid repository or commit in sources.json: {repository}")
        git_dir = directory / (repository.split("/")[1] + ".git")
        if fetch:
            git("init", "--bare", str(git_dir))
            git(
                "fetch", "--no-tags", "--depth=1", f"https://github.com/{repository}.git",
                commit, git_dir=git_dir,
            )

        identified = git("rev-parse", f"{commit}^{{commit}}", git_dir=git_dir)
        if identified.decode().strip() != commit:
            raise ValueError(f"Commit mismatch for {repository}")
        date = git("show", "-s", "--format=%cs", commit, git_dir=git_dir).decode().strip()
        if date != source["commit_date"]:
            raise ValueError(f"Commit date mismatch for {repository}")
        license_text = git("show", f"{commit}:{source['license_file']}", git_dir=git_dir)
        if hashlib.sha256(license_text).hexdigest() != source["license_sha256"]:
            raise ValueError(f"License digest mismatch for {repository}")

        cited_links = [link for link in links if link["repository"] == repository]
        for link in cited_links:
            if link["commit"] != commit:
                raise ValueError(f"Citation commit mismatch for {repository}: {link['path']}")
            body = git("show", f"{commit}:{link['path']}", git_dir=git_dir)
            if not (1 <= int(link["start"]) <= int(link["end"]) <= len(body.splitlines())):
                raise ValueError(
                    f"Invalid range for {repository}/{link['path']}: "
                    f"{link['start']}-{link['end']}"
                )
        print(f"{repository} {commit}: license and {len(cited_links)} citations verified")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--objects-dir", type=Path,
        help="Use existing bare repositories named <repo>.git and skip network fetches.",
    )
    args = parser.parse_args()
    manifest = json.loads((HERE / "sources.json").read_text(encoding="utf-8"))
    sources = {source["repository"]: source for source in manifest["repositories"]}
    report = (HERE / "README.md").read_text(encoding="utf-8")
    links = [match.groupdict() for match in SOURCE_LINK.finditer(report)]
    used_repositories = {link["repository"] for link in links}
    if report.count("/blob/") != len(links) or used_repositories != sources.keys():
        raise ValueError("Readme source links and sources.json do not agree")

    if args.objects_dir is not None:
        verify(args.objects_dir, sources, links, fetch=False)
    else:
        with tempfile.TemporaryDirectory(prefix="rr-source-review-") as directory:
            verify(Path(directory), sources, links, fetch=True)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as exc:
        sys.exit(f"Git failed with status {exc.returncode}: {exc.stderr.decode(errors='replace').strip()}")
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        sys.exit(str(exc))
