"""Import portable evidence from the private Project Hub Actions workflow."""
import hashlib
import io
import json
import os
import re
import selectors
import stat
import subprocess
import zipfile
import zlib
from time import monotonic

from jsonschema.exceptions import ValidationError

from evidence import validate
from github_checks import UTC, positive, valid_sha
from review import unique
from scan import get

WORKFLOW = ".github/workflows/hub-scan.yml"
REPO = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9-]{0,38}/(?!\.{1,2}$)[a-zA-Z0-9_.-]{1,100}")
RUNS = (".workflow_runs | map({id, run_attempt, path, status, event, head_branch, head_sha, "
        "repo_id: .repository.id, head_repo_id: .head_repository.id})")
ARTIFACTS = (".artifacts | map({id, name, size_in_bytes, expired, created_at, digest, "
             "run: (.workflow_run | {id, repository_id, head_repository_id, head_branch, head_sha})})")
MAX_EVIDENCE = 4 * 1024 * 1024
MAX_ZIP = MAX_EVIDENCE + 64 * 1024
TIMEOUT = 45
REQUEST_ERRORS = (OSError, ValueError, RecursionError, subprocess.SubprocessError)
PACKET_ERRORS = (*REQUEST_ERRORS, ValidationError, zipfile.BadZipFile, EOFError, RuntimeError, zlib.error)


def validate_repo(repo):
    if not isinstance(repo, str) or not REPO.fullmatch(repo):
        raise ValueError("expected GitHub owner/repository")
    return repo


def _pages(endpoint, fields, counts):
    separator = "&" if "?" in endpoint else "?"
    try:
        for page in range(1, 101):
            result = get(f"{endpoint}{separator}per_page=100&page={page}", fields)
            if not isinstance(result, list) or len(result) > 100:
                raise ValueError("invalid Actions page")
            yield from result
            if len(result) < 100:
                return
    except REQUEST_ERRORS:
        pass
    counts["failed"] += 1


def _download(endpoint):
    command = ["gh", "api", "--hostname", "github.com", "--method", "GET", endpoint]
    data = bytearray()
    deadline = monotonic() + TIMEOUT
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as process:
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                while len(data) <= MAX_ZIP:
                    remaining = deadline - monotonic()
                    if remaining <= 0 or not selector.select(remaining):
                        raise ValueError("artifact download timed out")
                    chunk = os.read(process.stdout.fileno(), min(65536, MAX_ZIP + 1 - len(data)))
                    if not chunk:
                        break
                    data.extend(chunk)
            if len(data) > MAX_ZIP or process.wait(timeout=max(0, deadline - monotonic())):
                raise ValueError("artifact download failed")
        finally:
            if process.poll() is None:
                process.kill()
    return data


def _packet(data, digest):
    if len(data) > MAX_ZIP:
        raise ValueError("artifact exceeds size limit")
    if digest is not None and digest != "sha256:" + hashlib.sha256(data).hexdigest():
        raise ValueError("artifact digest mismatch")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        members = archive.infolist()
        if len(members) != 1:
            raise ValueError("expected a single evidence file")
        member = members[0]
        if (member.orig_filename != "evidence.json" or member.filename != "evidence.json"
                or stat.S_IFMT(member.external_attr >> 16) not in (0, stat.S_IFREG)
                or member.flag_bits & 1
                or member.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                or not 0 < member.file_size <= MAX_EVIDENCE):
            raise ValueError("invalid evidence file")
        with archive.open(member) as stream:
            raw = stream.read(MAX_EVIDENCE + 1)
        if len(raw) != member.file_size:
            raise ValueError("invalid evidence size")
    packet = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    validate(packet)
    if any("local_git" in item["checks"] for item in packet["policy"]):
        raise ValueError("local-only evidence in Actions artifact")
    return packet


def _candidates(base, repo_id, counts):
    eligible = {}
    for run in _pages(f"{base}/actions/workflows/hub-scan.yml/runs?branch=main", RUNS, counts):
        if (isinstance(run, dict) and run.get("path") == WORKFLOW
                and run.get("status") == "completed" and run.get("head_branch") == "main"
                and run.get("event") in ("schedule", "workflow_dispatch")
                and positive(run.get("id")) and positive(run.get("run_attempt"))
                and valid_sha(run.get("head_sha")) and positive(run.get("repo_id"))
                and positive(run.get("head_repo_id"))
                and run["repo_id"] == run["head_repo_id"] == repo_id):
            eligible[f'hub-evidence-{run["id"]}-{run["run_attempt"]}'] = (run["id"], run["head_sha"])
    if not eligible:
        return
    for artifact in _pages(f"{base}/actions/artifacts", ARTIFACTS, counts):
        if not isinstance(artifact, dict) or not isinstance(artifact.get("name"), str):
            counts["failed"] += 1
            continue
        provenance = eligible.get(artifact["name"])
        if provenance is None:
            continue
        run = artifact.get("run")
        if (not isinstance(run, dict) or not positive(artifact.get("id"))
                or not isinstance(artifact.get("expired"), bool)
                or not all(positive(run.get(key)) for key in ("id", "repository_id", "head_repository_id"))
                or (run["id"], run.get("head_sha")) != provenance or run.get("head_branch") != "main"
                or run["repository_id"] != repo_id or run["head_repository_id"] != repo_id):
            counts["failed"] += 1
            continue
        yield artifact


def sync(repo, known, store, *, latest_only=False, verify_source=None):
    """Store validated packets and return numeric outcomes for this import."""
    repo = validate_repo(repo)
    base = f"repos/{repo}"
    counts = dict(saved=0, skipped=0, failed=0, expired=0)
    try:
        identity = get(base, "{id, full_name, private, visibility}")
        if (not isinstance(identity, dict) or not positive(identity.get("id"))
                or identity.get("private") is not True or identity.get("visibility") != "private"
                or not isinstance(identity.get("full_name"), str)
                or identity["full_name"].casefold() != repo.casefold()):
            raise ValueError("invalid private repository identity")
        if verify_source:
            verify_source(identity["id"])
    except REQUEST_ERRORS:
        counts["failed"] += 1
        return counts

    candidates = _candidates(base, identity["id"], counts)
    if latest_only:
        dated = []
        for artifact in candidates:
            stamp = artifact.get("created_at")
            if not isinstance(stamp, str) or not UTC.fullmatch(stamp):
                counts["failed"] += 1
                continue
            dated.append(artifact)
        candidates = sorted(dated, key=lambda a: (a["created_at"], a["id"]), reverse=True)
    seen = set()
    for artifact in candidates:
        artifact_id = artifact["id"]
        if artifact_id in seen:
            continue
        seen.add(artifact_id)
        if known(artifact_id):
            counts["skipped"] += 1
            continue
        if artifact["expired"]:
            counts["expired"] += 1
            continue
        try:
            size = artifact.get("size_in_bytes")
            if not positive(size) or size > MAX_ZIP:
                raise ValueError("invalid artifact size")
            packet = _packet(_download(f"{base}/actions/artifacts/{artifact_id}/zip"), artifact.get("digest"))
        except PACKET_ERRORS:
            counts["failed"] += 1
            continue
        try:
            store(artifact_id, packet)
        except (ValueError, ValidationError):
            counts["failed"] += 1
            continue
        counts["saved"] += 1
        if latest_only:
            break
    return counts
