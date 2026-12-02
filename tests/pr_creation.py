"""The offline harness's create scenario: an empty base/head pair until its first PR."""

import json
from urllib.parse import parse_qs, urlsplit


def create_pulls(harness, number=3, *, output=None):
    repo = "acme/app"
    url = f"https://github.com/{repo}/pull/{number}"
    calls = []
    branches = set()
    fallback = harness.runtime.github.raw

    async def gh(*args, payload=None, token=""):
        if args[:2] == ("api", f"repos/{repo}"):
            return json.dumps({"full_name": repo, "default_branch": "main"})
        if args[:2] == ("auth", "token"):
            return "synthetic"
        if args[:2] == ("api", "user"):
            return json.dumps({"login": "writer", "id": 31})
        if args[0] == "api" and args[1].startswith(f"repos/{repo}/pulls?"):
            assert token == "synthetic"
            params = parse_qs(urlsplit(args[1]).query)
            head = params["head"][0].removeprefix("acme:")
            base = params["base"][0]
            calls.append(args)
            if (head, base) not in branches:
                return "[]"
            return json.dumps(
                [
                    {
                        "number": number,
                        "html_url": url,
                        "state": "open",
                        "user": {"login": "writer", "id": 31},
                        "base": {"ref": base, "repo": {"full_name": repo}},
                        "head": {"ref": head, "repo": {"full_name": repo}},
                    }
                ]
            )
        if args[:2] == ("pr", "create"):
            assert token == "synthetic"
            calls.append(args)
            branches.add((args[args.index("--head") + 1], args[args.index("--base") + 1]))
            return output if output is not None else f"Creating pull request\n{url}\n"
        if args[:2] == ("pr", "view"):
            return json.dumps({"url": url, "state": "OPEN", "statusCheckRollup": []})
        return await fallback(*args, payload=payload, token=token)

    harness.runtime.github.raw = gh
    return calls
