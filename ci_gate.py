"""Read-only GitHub.com gate for a same-repository PR and exact Actions job names."""

import json
import re
import subprocess

import programs


def _get(endpoint):
    try:
        result = subprocess.run(
            ["gh", "api", "--hostname", "github.com", "--method", "GET", endpoint],
            executable=programs.start("gh"), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, check=True, timeout=30,
        )
        data = json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        # Do not surface CLI output or a URL containing user input.
        raise ValueError("GitHub 조회 실패. gh 설치, 인증, 읽기 권한과 연결을 확인하세요.") from None
    if not isinstance(data, dict):
        raise ValueError("GitHub 응답 형식 오류")
    return data


def _assert_head(repo, pr, sha):
    pull = _get(f"repos/{repo}/pulls/{pr}")
    if (pull["number"] != pr or pull["state"] != "open"
            or pull["head"]["sha"] != sha
            or pull["head"]["repo"]["full_name"].lower() != repo.lower()
            or pull["base"]["repo"]["full_name"].lower() != repo.lower()):
        raise ValueError("열린 PR, 동일 저장소, 후보 SHA 일치 여부를 확인하세요.")


def check_ci(repo: str, pr: int, sha: str, required: list) -> dict:
    """Return a point-in-time receipt. No retries, polling or GitHub mutations."""
    if (not isinstance(repo, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+", repo)
            or repo.split("/")[1] in (".", "..")
            or type(pr) is not int or pr < 1
            or not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha)):
        raise ValueError("저장소 이름, PR 번호 또는 전체 커밋 SHA가 올바르지 않습니다.")
    if (not isinstance(required, list) or not required
            or any(not isinstance(n, str) or not n.strip() or n != n.strip() for n in required)
            or len(required) != len(set(required))):
        raise ValueError("필수 Actions 검사 이름을 중복 없이 지정하세요.")

    try:
        _assert_head(repo, pr, sha)
        # Ask for the latest checks, including pending runs. Never filter by success.
        data = _get(f"repos/{repo}/commits/{sha}/check-runs?filter=latest&per_page=100")
        runs = data["check_runs"]
        if (not isinstance(runs, list) or type(data["total_count"]) is not int
                or data["total_count"] != len(runs) or len(runs) > 100):
            raise ValueError("CI 목록이 불완전하거나 단일 페이지 범위를 초과했습니다.")
        checks = []
        for name in required:
            matches = [run for run in runs if run["name"] == name]
            if len(matches) != 1:
                raise ValueError("필수 검사가 누락됐거나 같은 이름의 최신 검사가 여러 개입니다.")
            run = matches[0]
            if (run["app"]["slug"] != "github-actions" or run["head_sha"] != sha
                    or type(run["id"]) is not int or run["id"] < 1
                    or run["status"] != "completed" or run["conclusion"] != "success"):
                raise ValueError("후보 SHA에 대한 필수 Actions 검사의 성공이 확인되지 않았습니다.")
            checks.append({"name": name, "id": run["id"], "conclusion": "success"})
        if len({c["id"] for c in checks}) != len(checks):
            raise ValueError("검사 ID 중복")
        _assert_head(repo, pr, sha)
    except (KeyError, TypeError, AttributeError):
        raise ValueError("PR 또는 검사 응답 필드가 불완전합니다.") from None
    return {"repo": repo, "pr": pr, "sha": sha, "checks": checks}
